import unittest
from types import SimpleNamespace
from service_report_draft import suggest_report

class ReportDraftTests(unittest.TestCase):
    rows=[{'id':'allowed','address':'Туран 55','complex':{'name':'ЖК Тест'},'apartment':{'number':'21'},'problem':'Замок'}]
    def test_model_cannot_reference_another_persons_request(self):
        bot=SimpleNamespace(configured=True,ask=lambda *args:{'answer':'{"request_id":"foreign","confident":true}'})
        result=suggest_report(bot,{'login':'tech'},self.rows,'Замок заменён',['after.jpg'])
        self.assertIsNone(result['request_id']);self.assertTrue(result['needs_confirmation'])
    def test_uncertain_selection_requires_the_employee_to_choose(self):
        bot=SimpleNamespace(configured=False)
        result=suggest_report(bot,{'login':'tech'},self.rows,'Сделано',['after.jpg'])
        self.assertIsNone(result['request_id']);self.assertEqual(len(result['candidates']),1)
    def test_exact_address_or_explicit_id_can_suggest_but_never_close(self):
        result=suggest_report(SimpleNamespace(configured=False),{'login':'tech'},self.rows,'Туран 55, квартира 21. Замок заменён.',['after.jpg'])
        self.assertEqual(result['request_id'],'allowed');self.assertTrue(result['needs_confirmation'])
