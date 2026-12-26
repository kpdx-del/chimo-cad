"""Reducer annotation companion to part_library. No geometry is emitted by this module."""
from pathlib import Path
import math,json,sys,part_library as pl
from assembly_checks import audit_assembly
path=Path(__file__).resolve().parents[1]/'library'/'gearbox.json'
lib=pl.load_catalog(path)
def require(ok,msg):
 if not ok:raise ValueError(msg)
def positive(x):return type(x) in (int,float) and math.isfinite(x) and x>0
def check(obj):
 require(obj['mode']=='course','只支持课程模式')
 allparts=obj['parts']; result={}; collection={}
 for r in allparts:
  i,k,p=r['id'],r['category'],r['p']
  require(i and i not in result and r['source'] and r['qty'],f'{i} 重号、缺来源或数量')
  cat=lib if pl.find_category(lib,k) else pl.load_catalog()
  entry=pl.find_category(cat,k)
  require(entry,f'{i} 未入库 {k}')
  rep=pl.check(cat,k,p)
  require(rep['status']=='ok',f'{i} 参数缺失或无效 {rep}')
  for a in entry['parameters']['required']:
   if a.get('positive'):require(positive(p[a['name']]),i+' 无效数值 '+a['name'])
  result[i]=p;collection.setdefault(k,[]).append(p)
  def need(cond,msg):require(cond,i+' '+msg)
  if k=='shaft_step':
   need(all(positive(l) and positive(d) for l,d in p['segments']) and abs(sum(l for l,d in p['segments'])-p['total'])<1e-6,'轴段与总长')
  if k=='bearing_dgbb':
   need(p['D']>p['d'] and p['journals']==[p['d']]*2 and p['seats']==[p['D']]*2,'轴承接口')
   need(p['fixed'] in ['A','B'] and p['seat_tol'][0].isupper() and p['journal_tol'][0].islower() and '/' not in p['seat_tol']+p['journal_tol'],'轴承配合须分列')
  if k=='keyed_joint':
   d=p['shaft'];b,h,L=p['key'];t,u=p['depths']
   need(p['form'] in ('A','B','C'),'普通平键型式')
   need(p['bore']==d and 0<b<L<=min(p['seat'],p['hub']) and 0<t<h and 0<u<h and t+u>=h,'孔轴、键长或槽深')
   need(p['bore_tol'][0].isupper() and (p['shaft_tol'][0].islower() or '待核' in p['shaft_tol']) and p['fits'][0][0].isupper() and p['fits'][1][0].isupper(),'公差带')
   for lo,hi,bb,hh,tt,uu in [(22,30,8,7,4,3.3),(30,38,10,8,5,3.3),(44,50,14,9,5.5,3.8),(50,58,16,10,6,4.3),(65,75,20,12,7.5,4.9)]:
    if lo<d<=hi:need((b,h,t,u)==(bb,hh,tt,uu),'普通平键与轴径不匹配')
  if k=='v_pulley':
   need(int(p['count'])==p['count'] and abs((p['count']-1)*p['pitch']+2*p['edge']-p['width'])<1e-6,'轮宽与槽距')
   need(abs(p['datum']+2*p['top']-p['od'])<1e-6,'带轮外径')
   tan=math.tan(math.radians(p['angle']/2))
   need(0<p['angle']<90 and p['groove']+2*p['top']*tan<min(p['pitch'],2*p['edge']) and p['groove']>2*p['bottom']*tan,'相邻槽或槽底重叠')
  if k=='helical_pair':
   need(p['hands'] in ['左右','右左'] and 0<p['beta']<90 and len(p['teeth'])==2 and all(positive(x) for x in p['teeth']+p['widths']) and abs(p['mn']*sum(p['teeth'])/2/math.cos(math.radians(p['beta']))-p['center'])<1e-4,'零变位中心距或旋向')
  if k=='radial_lip_seal':
   a,b=p['occupied'];c,e=p['thread'];s,t=p['track']
   need(p['D']>p['d'] and s<=a<b<=t and b-a==p['width'] and c<e and (e<=s or c>=t),'油封与螺纹干涉或跑道越界')
  if k=='bearing_cover':need(p['seat']<p['pcd']<p['outside'],'端盖孔圈')
  if k=='spacer':need(p['outer_diameter']>p['inner_diameter'],'隔套')
  if k=='belt_drive':need(r['qty']==p['count'] and p['count']>=math.ceil(p['power']/p['capacity']),'根数不足')
 for stk in collection.get('axial_stack',[]):
  require(any(r['id']==stk['bearing'] and r['category']=='bearing_dgbb' for r in allparts),'缺深沟球轴承关联')
  b=result[stk['bearing']];s=stk['side'];rd,rD,rw=stk['ring'];nd,nD,tn=stk['nut']
  method=stk.get('locking','washer')
  require(method in ('washer','integral'),'未知止动方式')
  require(all(positive(x) for x in stk['ring']+stk['nut']),'锁紧件数值')
  require(b['fixed']==s and rd==b['d'] and nd<=rd<rD<b['D'] and nd<nD and max(nD,rD)<stk['cavity'],'固定端锁紧件配合或腔径')
  if method=='washer':
   require(stk.get('washer') and all(positive(x) for x in stk['washer']),'缺止动垫圈尺寸')
   wd,wD,tw=stk['washer']
   require(nd==wd and rd<wD<stk['cavity'],'止动垫圈配合或腔径')
  else:
   require('washer' not in stk and nD>rd,'自带止动须直接压住压环，不叠用止动垫圈')
   tw=0
  require(b['width']/2<stk['end']<b['width']/2+rw and b['width']/2+rw+tw+tn<=stk['limit'],'压环未越肩或名义轴向空间不足')
 if 'belt_drive' in collection:
  wheels=collection.get('v_pulley',[]);belts=collection['belt_drive']
  require(len(belts)==1 and len(wheels)==2,'本检查适用一对开口带轮')
  belt=belts[0];a=belt['center'];d,D=sorted(v['datum'] for v in wheels)
  require(abs(2*a+math.pi*(D+d)/2+(D-d)**2/(4*a)-belt['length'])<.1,'基准带长')
  for v in wheels:
   j=result[v['joint']]
   require(v['hub']==j['hub'] and v['count']==belt['count'] and v['profile']==belt['profile'],'两轮毂长、槽数或带型不符')
 require(bool(result),'清单为空')
 assembly=audit_assembly({row['id']:row for row in allparts},obj.get('assembly',[]),obj.get('plates'))
 if 'space' in obj:
  from assembly_space import audit_space
  space=audit_space(obj['space'],parts=result)
  assembly['issues'].extend(space.pop('issues'))
  assembly['space']=space
  if assembly['status']!='blocked':assembly['status']=space['status']
 status={'blocked':'course_blocked','review':'course_review','not_applicable':'course_checked'}[assembly['status']]
 return dict(count=len(result),categories=sorted(collection),status=status,assembly=assembly,formal_available=False,pending=obj.get('review',[]))
if __name__=='__main__':
 op,*vals=sys.argv[1:]
 if op=='list':data=pl.list_categories(lib)
 elif op=='search':data=pl.search(lib,vals[0])
 elif op=='show':data=pl.find_category(lib,vals[0]);require(data,'未入库')
 elif op=='check':
  if len(vals) not in (1,2):raise SystemExit('check 项目.json [路径.json]')
  project=pl.load_catalog(vals[0])
  if len(vals)==2:
   require('assembly' not in project,'清单已含 assembly，不能同时指定外部路径')
   project['assembly']=pl.load_catalog(vals[1])
  data=check(project)
 else:raise SystemExit('list | search 关键词 | show 类别ID | check 项目.json')
 print(json.dumps(data,ensure_ascii=False,indent=2))
 if op=='check' and data['assembly']['status']=='blocked':raise SystemExit(1)
