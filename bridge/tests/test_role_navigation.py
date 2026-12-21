import unittest
from types import SimpleNamespace
from fastapi import HTTPException
from role_navigation import RoleNavigation, SERVICE_LEAD, SERVICE_TECH

P1='ba64ecbe-8a12-4812-981d-6ad9811b99a7'
P2='eb4e8b74-972f-42ff-8da8-c72cf4d35165'

class Source:
    def call(self,*args,**kwargs):
        return [{'id':P1,'full_name':'Дмитрий'},{'id':P2,'full_name':'Александр'}]

class RoleNavigationTests(unittest.TestCase):
    def setUp(self):
        self.auth=SimpleNamespace(users={
            'admin':{'agents':None,'name':'Админ'},
            'manager':{'agents':['manager'],'name':'Данил'},
            'lead':{'agents':[],'name':'Руководитель','service_role':'lead'},
            'dmitry':{'agents':[],'name':'Дмитрий','service_role':'technician','profile_id':P1},
        })
        self.nav=RoleNavigation(self.auth,lambda:[{'key':'manager','people':['Менеджер'],'roles':['Продажи']},
                                                {'key':'montazh','people':['Александр'],'roles':['Монтаж']}],Source())

    def test_admin_has_core_and_service_in_one_catalog(self):
        rows=self.nav.catalog('admin')
        self.assertEqual({r['key'] for r in rows},{'manager','montazh',SERVICE_LEAD,SERVICE_TECH+P1,SERVICE_TECH+P2})
        self.assertTrue(all(r['url'].startswith('/app?agent=') for r in rows))
        self.assertEqual(self.nav.service_view('admin',SERVICE_TECH+P2)['profile_id'],P2)

    def test_admin_sees_real_service_lead_not_own_name(self):
        card=next(r for r in self.nav.catalog('admin') if r['key']==SERVICE_LEAD)
        self.assertEqual(card['people'],['Руководитель'])
        self.auth.users['lead']['name']='Игорь'
        self.assertEqual(next(r for r in self.nav.catalog('admin') if r['key']==SERVICE_LEAD)['people'],['Игорь'])
        self.assertEqual(next(r for r in self.nav.catalog('lead'))['people'],['Игорь'])

    def test_service_staff_only_see_their_authorized_role(self):
        self.assertEqual([r['key'] for r in self.nav.catalog('dmitry')],[SERVICE_TECH+P1])
        self.assertEqual([r['key'] for r in self.nav.catalog('lead')],[SERVICE_LEAD])
        self.assertEqual(self.nav.default('dmitry'),SERVICE_TECH+P1)
        for login,key in [('dmitry',SERVICE_TECH+P2),('dmitry',SERVICE_LEAD),('manager',SERVICE_LEAD)]:
            with self.assertRaises(HTTPException) as exc:self.nav.service_view(login,key)
            self.assertEqual(exc.exception.status_code,403)

    def test_core_staff_cannot_choose_service_by_forging_role(self):
        self.assertEqual([r['key'] for r in self.nav.catalog('manager')],['manager'])
        for key in (SERVICE_TECH+P1,SERVICE_TECH+'invalid'):
            with self.assertRaises(HTTPException):self.nav.service_view('manager',key)
        self.assertEqual(self.nav.service_view('admin',SERVICE_LEAD)['role'],'lead')

    def test_source_outage_does_not_remove_core_roles(self):
        self.nav.source.call=lambda *a,**k: (_ for _ in ()).throw(HTTPException(503,'Unavailable'))
        self.assertEqual({r['key'] for r in self.nav.catalog('admin')},{'manager','montazh',SERVICE_LEAD})

    def test_role_selection_does_not_mutate_the_logged_in_account(self):
        self.nav.service_view('admin',SERVICE_TECH+P1)
        self.assertIsNone(self.auth.users['admin']['agents'])
        self.assertNotIn('service_role',self.auth.users['admin'])
        with self.assertRaises(HTTPException):self.nav.service_view('admin',SERVICE_TECH+'11111111-1111-4111-8111-111111111111')
