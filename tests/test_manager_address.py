import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from engine import fill

ASK = "{deal}: {managerName|менеджер}, загрузи договор."


class ManagerAddress(unittest.TestCase):
    def test_unassigned_manager_is_addressed_by_role(self):
        self.assertEqual(fill(ASK, {"name": "ЖК Отау", "managerName": "Не назначен"}), "ЖК Отау: менеджер, загрузи договор.")

    def test_missing_manager_uses_role(self):
        self.assertEqual(fill(ASK, {"name": "ЖК Отау"}), "ЖК Отау: менеджер, загрузи договор.")

    def test_assigned_manager_keeps_the_name(self):
        self.assertEqual(fill(ASK, {"name": "ЖК Отау", "managerName": "Влад"}), "ЖК Отау: Влад, загрузи договор.")


if __name__ == "__main__":
    unittest.main()
