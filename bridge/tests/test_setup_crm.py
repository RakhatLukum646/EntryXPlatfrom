import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup_crm import sync_kanban_columns


class BoardCRM:
    def __init__(self):
        self.views = [{'id': 'board', 'name': 'By Stage', 'type': 'KANBAN', 'mainGroupByFieldMetadataId': 'stage'},
                      {'id': 'other', 'type': 'KANBAN', 'mainGroupByFieldMetadataId': 'owner'}]
        self.groups = [{'id': 'old', 'viewId': 'board', 'fieldValue': 'DOGOVOR', 'position': 0, 'isVisible': True},
                       {'id': 'sale', 'viewId': 'board', 'fieldValue': 'SALES_NEW', 'position': 15, 'isVisible': False},
                       {'id': 'unrelated', 'viewId': 'other', 'fieldValue': 'SALES_NEW', 'position': 99, 'isVisible': True}]
        self.calls = []

    def list(self, table):
        return copy.deepcopy(self.views if table.endswith('/views') else self.groups)

    def _req(self, method, path, json):
        self.calls.append((method, path, json))
        if method == 'PATCH':
            next(g for g in self.groups if g['id'] == path.rsplit('/', 1)[-1]).update(json)
        else:
            self.groups.append({'id': 'created', **json})


class KanbanOrderTests(unittest.TestCase):
    def test_reorders_existing_groups_without_recreating_or_unhiding(self):
        crm = BoardCRM()
        sync_kanban_columns(crm, 'stage', ['SALES_NEW', 'SALES_SIGN', 'DOGOVOR'])
        groups = {g['id']: g for g in crm.groups}
        self.assertEqual(groups['sale']['position'], 0)
        self.assertFalse(groups['sale']['isVisible'])
        self.assertEqual(groups['old']['position'], 2)
        self.assertEqual(groups['unrelated']['position'], 99)
        self.assertEqual(groups['created']['fieldValue'], 'SALES_SIGN')
        self.assertEqual(groups['created']['position'], 1)
        self.assertEqual([method for method, _, _ in crm.calls].count('POST'), 1)

    def test_second_run_leaves_synced_board_unchanged(self):
        crm = BoardCRM()
        values = ['SALES_NEW', 'SALES_SIGN', 'DOGOVOR']
        sync_kanban_columns(crm, 'stage', values)
        crm.calls.clear()
        sync_kanban_columns(crm, 'stage', values)
        self.assertEqual(crm.calls, [])


if __name__ == '__main__':
    unittest.main()
