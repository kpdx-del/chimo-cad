from pathlib import Path
import json,sys,unittest
r=Path(__file__).resolve().parents[1];sys.path.insert(0,str(r/'scripts'))
import gearbox_library as g
class TestReduction(unittest.TestCase):
 def setUp(self):
  self.obj=g.pl.load_catalog(r/'examples/gearbox-course.json')
  self.p={v['id']:v['p'] for v in self.obj['parts']}
 def test_full(self):
  self.assertEqual(g.check(self.obj)['count'],47)
  self.assertFalse(g.check(self.obj)['formal_available'])
  self.assertEqual(len(g.pl.list_categories(g.lib)),14)
 def test_missing(self):
  self.p['K3'].pop('fits')
  with self.assertRaises(ValueError):g.check(self.obj)
 def test_defects(self):
  for i,k,val in [('K2','form','?'),('KM7+MB7','ring',[40,50,.5]),('KM11+MB11','cavity',78),('KM11+MB11','limit',31),('大带轮','width',48),('大带轮','count',3),('小带轮','hub',63),('小带轮','groove',17),('K4','depths',[7.5,4.3]),('K2','bore',35),('K1','key',[10,8,90]),('高速齿轮轴','total',405),('6308','journal_tol','H7/k6'),('6309','seats',[100,90]),('低速级','hands','右右'),('高速级','center',146),('高速油封','occupied',[-32,-24]),('低速油封','thread',[287,319]),('V带','capacity',1.5),('V带','center',540),('Ⅰ左隔套','outer_diameter',39),('6312A','pcd',172),('小带轮','edge',-1)]:
   with self.subTest(i=i,k=k):
    old=self.p[i][k];self.p[i][k]=val
    with self.assertRaises(ValueError):g.check(self.obj)
    self.p[i][k]=old
if __name__=='__main__':unittest.main()