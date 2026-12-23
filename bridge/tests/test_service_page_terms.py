"""A list page reads contract terms in one pass and writes only what changed."""
import sqlite3
import uuid

from service_business import ServiceBusiness
from service_workflow import ServiceWorkflow


def stored(path):
    with sqlite3.connect(path) as db:
        rows = db.execute('SELECT id,body FROM service_request_terms ORDER BY id').fetchall()
    db.close()
    return rows


def test_page_terms_match_single_lookups_and_are_written_once(tmp_path):
    path = tmp_path / 'tasks.db'
    business = ServiceBusiness(path)
    rows = [{'id': str(uuid.uuid4()), 'status': 'open', 'complex_id': None, 'created_at': '2026-12-01'}
            for _ in range(3)]

    page = business.snapshots([(row, None) for row in rows])

    assert page == [business.snapshot(row) for row in rows]
    assert len(stored(path)) == 3
    before = path.read_bytes()
    business.snapshots([(row, None) for row in rows])
    assert path.read_bytes() == before

    business.snapshots([({**rows[0], 'status': 'closed', 'closed_at': '2026-12-02'}, None)])
    assert 'completed_at' in dict(stored(path))[rows[0]['id']]


def test_visits_of_a_page_are_read_together(tmp_path):
    workflow = ServiceWorkflow(tmp_path / 'tasks.db')
    with workflow.connect() as db:
        db.execute('INSERT INTO service_visits VALUES(?,?,?)', ('a', '{"phase":"assigned"}', 1))

    assert workflow.get_many(['a', 'b']) == {'a': {'phase': 'assigned'}}
    assert workflow.get_many([]) == {}
