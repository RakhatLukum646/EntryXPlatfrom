import unittest
import test_target_flow as flow
from engine import STEP_CATALOG

class FactoryContactTests(unittest.TestCase):
    def setUp(self):
        self.case=flow.TargetFlowTests();self.case.setUp();self.addCleanup(self.case.tearDown)

    def test_confirmed_full_factory_address_is_reused_for_new_deals(self):
        row=self.case.start('5/2',stage='POGRUZKA')
        self.case.crm.update('opportunities','project1',{'factory':'ООО Завод А'})
        self.case.engine.answer(row[0],0,fields={'pickupAddress':'Ижевск, ул. Заводская 15, склад 4, ворота 2','factoryContact':'Сидоров +7 700 111 22 33'})
        suggested=self.case.engine.suggested(STEP_CATALOG['5/2'],{'id':'new','factory':'Завод А'})
        self.assertEqual(suggested['pickupAddress'],'Ижевск, ул. Заводская 15, склад 4, ворота 2')
        self.assertIn('Сидоров',suggested['factoryContact'])
        self.assertEqual(self.case.store.factory_contact('Другой завод'),{})

    def test_factory_corrections_have_actor_history_and_do_not_replace_deal_fields(self):
        self.case.store.save_factory_contact('Завод А','Полный адрес','Телефон','logistics@entryx.kz')
        self.case.store.save_factory_contact('Завод А','Новый адрес, ворота 3','Другой телефон','procurement@entryx.kz')
        count=self.case.store.db.execute('SELECT COUNT(*) FROM factory_contact_history').fetchone()[0]
        self.assertEqual(count,2)
        proposed=self.case.engine.suggested(STEP_CATALOG['5/2'],{'id':'new','factory':'Завод А','pickupAddress':'Согласованный адрес'})
        self.assertNotIn('pickupAddress',proposed)
