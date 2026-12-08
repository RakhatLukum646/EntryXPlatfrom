import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bridge'))
from document_aliases import DocumentAliases,AliasChange
from delivery_docs import compare
from engine import Store

class AliasTests(unittest.TestCase):
    def test_only_confirmed_names_match_and_quantities_still_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'test.db')
            aliases=DocumentAliases(store)
            invoice={'items':[{'name':'Дверь ДМ 2080 760','qty':'10','sum':'1000'}],'totals':{'sum':'1000','qty':'10'}}
            spec={'items':[{'name':'Дверь ДМ Техническая','qty':'10','sum':'1000'}],'totals':{'sum':'1000','qty':'10'}}
            self.assertEqual(compare(invoice,spec)['status'],'mismatch')
            aliases.save('deal',AliasChange(task_id='task',agent='zakupka',source_name='Дверь ДМ 2080 760',target_name='Дверь ДМ Техническая'),'Юлия')
            self.assertEqual(compare(invoice,spec,aliases.mappings('deal'))['status'],'verified')
            self.assertEqual(compare(invoice,spec,aliases.mappings('other-deal'))['status'],'mismatch')
            invoice['items'][0]['qty']='8'
            self.assertEqual(compare(invoice,spec,aliases.mappings('deal'))['status'],'mismatch')
            self.assertEqual(aliases.rows('deal')[0]['actor'],'Юлия')
            store.db.close()
