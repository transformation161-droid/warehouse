"""Small invented arithmetic, independent of any company workbook."""
import unittest
from server.statement_domain import metrics, graphs, statement_key, calendar_period

def row(**values):
    if values.get('reportPeriod') and 'date' not in values:
        y,q=values['reportPeriod'].split('-Q');values['date']=f'{y}-{(int(q)-1)*3+1:02d}-03'
    return {'date':'2031-04-03','document':'ДЕМО · Акт-A','siteId':'synthetic-a','siteName':'ДЕМО · Север',
            'decisionType':'Списание','toolType':'ДЕМО · Дрель','reason':'Недостача',
            'quantity':'2','cost':'70','residual':'30','reimbursable':'9','reimbursed':'11',
            'reportPeriod':'2031-Q2',**values}

class Calculations(unittest.TestCase):
    def test_calendar_source_and_invalid_dates_preserve_original_values(self):
        value=row(date='2026-11-30',reportPeriod='2021-Q1')
        original=dict(value)
        self.assertEqual(calendar_period(value['date']),'2026-Q4')
        self.assertTrue(graphs([value],2026)['groups']['sites']['series'])
        self.assertFalse(graphs([value],2021)['groups']['sites']['series'])
        self.assertEqual(value,original)
        for invalid in (None,'','2026-02-30','2026-99-30',2026,'2026-W12-1'):
            self.assertEqual(calendar_period(invalid),'')
            
    def test_key_uses_site_original_date_and_trimmed_act_only(self):
        a=statement_key('a','2031-04-03',' A ')
        self.assertEqual(a,statement_key('a','2031-04-03','A'))
        for args in [('b','2031-04-03','A'),('a','2031-04-04','A'),('a','2031-04-03','B')]:
            self.assertNotEqual(a,statement_key(*args))

    def test_exact_row_amounts_no_quantity_multiplier_and_missing_is_not_zero(self):
        m=metrics([row(),row(quantity='0',cost='0',residual=None,reimbursable=None,reimbursed='0')])
        self.assertEqual(m['quantity']['value'],'2')
        self.assertEqual(m['cost']['value'],'70')
        self.assertEqual(m['residual']['value'],'30')
        self.assertFalse(m['residual']['complete'])
        self.assertEqual(metrics([row(residual=None)])['residual']['value'],None)
        self.assertEqual(metrics([row(residual='0')])['residual']['value'],'0')
        other=metrics([row(decisionType='Передача',quantity='5',cost='900')])
        self.assertIsNone(other['quantity']['value'])

    def test_unlinked_recovery_is_visible_as_unresolved_not_added_twice(self):
        m=metrics([row(),row(decisionType='Возмещение')])
        self.assertEqual(m['reimbursed']['value'],'11')
        self.assertEqual(m['reimbursed']['unresolvedRows'],1)
        self.assertFalse(m['reimbursed']['complete'])

    def test_quarter_sum_before_difference_zero_missing_and_year_boundaries(self):
        rows=[row(reportPeriod='2031-Q1',residual='10'),row(reportPeriod='2031-Q1',residual='5'),
              row(reportPeriod='2031-Q2',residual='0'),row(reportPeriod='2031-Q4',residual='3'),
              row(reportPeriod='2030-Q1',residual='999')]
        g=graphs(rows,2031)['groups']['sites']['series'][0]
        self.assertEqual(g['residual'],['15','0',None,'3'])
        self.assertEqual(g['delta'],['-15',None,None,'-12'])

    def test_partial_graph_amounts_and_differences_are_marked(self):
        values=graphs([row(reportPeriod='2031-Q1',residual='4'),row(residual='8'),row(residual=None)],2031)
        s=values['groups']['sites']['series'][0]
        self.assertEqual(s['residual'][:2],['4','8'])
        self.assertEqual(s['delta'][0],'4')
        self.assertEqual(s['partial']['residual'][:2],[False,True])
        self.assertTrue(s['partial']['delta'][0])
        self.assertFalse(s['partial']['quantity'][1])

class ReleaseRoutePolicy(unittest.TestCase):
    def test_explicit_statement_methods_preserve_feature_gate_and_deny_unknown_writes(self):
        import os
        from unittest.mock import patch
        from fastapi import HTTPException
        from server.offline_release import Policy
        policy=Policy('off','a'*32,frozenset())
        with patch.dict(os.environ,{'KSU_WRITEOFF_ANALYTICS_ENABLED':'on'}):
            for path,method in [('/api/writeoff-statements','GET'),('/api/writeoff-statements','POST'),
                ('/api/writeoff-statements-overview','GET'),('/api/writeoff-statements/export.csv','GET'),
                ('/api/writeoff-statements/'+'a'*64+'/history','GET'),
                ('/api/decision-imports/'+'a'*32+'/statement-confirm','POST'),
                ('/api/decision-imports/'+'a'*32+'/statement-comparison','GET')]:
                policy.routes(path,method)
            for path,method in [('/api/writeoff-statements','DELETE'),
                 ('/api/writeoff-statements/'+'a'*64+'/unknown','POST')]:
                with self.assertRaises(HTTPException):policy.routes(path,method)
        with patch.dict(os.environ,{'KSU_WRITEOFF_ANALYTICS_ENABLED':'off'}):
            with self.assertRaises(HTTPException):policy.routes('/api/writeoff-statements','GET')
