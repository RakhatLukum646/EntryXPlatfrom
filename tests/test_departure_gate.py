import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bridge'))
import test_target_flow as flow
from engine import checks_of,step_of

class DepartureGateTests(unittest.TestCase):
    def setUp(self):
        self.case=flow.TargetFlowTests();self.case.setUp();self.addCleanup(self.case.tearDown)
    def test_departure_waits_for_both_accounting_and_snt_and_announces_once(self):
        row=self.case.start('5/19',stage='POGRUZKA',wave=2)
        deal=self.case.crm.get('opportunities','project1')
        self.case.engine.try_advance(deal,'POGRUZKA')
        self.assertEqual(self.case.crm.get('opportunities','project1')['stage'],'POGRUZKA')
        self.case.engine.answer(row[0],0,checks=checks_of(step_of(row),deal))
        self.case.engine.on_task_done(row[0])
        deal=self.case.crm.get('opportunities','project1')
        self.assertEqual(deal['stage'],'POGRUZKA')
        self.assertIn('СНТ',self.case.store.deal('project1')[2])
        self.case.crm.update('opportunities','project1',{'sntIssued':True,'sntNumber':'12345'})
        self.case.engine.try_advance(self.case.crm.get('opportunities','project1'),'POGRUZKA')
        self.assertEqual(self.case.crm.get('opportunities','project1')['stage'],'V_PUTI')
        count=self.case.store.db.execute("SELECT COUNT(*) FROM event WHERE kind='group' AND text='В группу: Выехала машина'").fetchone()[0]
        self.assertEqual(count,1)
