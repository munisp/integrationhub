import unittest
from server import Hub
from finance import command

class WindowTests(unittest.TestCase):
    def setUp(self):
        self.h=Hub()
        self.addCleanup(self.h.close)
    def call(self,action,code=200,**data):
        status,out=command(self.h.engines['ST'],'ST',action,data)
        self.assertEqual(status,code,out)
        return out
    def send(self,r,amount=100,code=200,**kw):
        return self.call('transfer',code,ref='DEMO-'+r,source='A1',target='B1',amount=amount,**kw)
    def test_rtgs_coexists_with_net(self):
        self.send('1')
        s=self.send('2',gross=True)['state']
        self.assertEqual(s['banks'][0]['position'],-100)
        self.assertEqual(s['banks'][0]['reserves'],149900)
        self.assertTrue(self.send('2',gross=True)['result']['replayed'])
        self.send('2',code=409)
        s=self.call('settle')['state']
        self.assertEqual(s['banks'][0]['reserves'],149800)
        self.assertEqual([b['id'] for b in s['settlements']],['NET-2','RTGS-1'])
    def test_gross_insufficient_is_atomic(self):
        self.send('1',150001,409,gross=True)
        self.assertEqual(self.call('state')['transfers'],[])
    def test_blocked_window(self):
        self.send('1',150001)
        self.call('schedule',minutes=2)
        s=self.call('tick',minutes=5)['state']
        self.assertEqual(s['last_window']['status'],'blocked by liquidity')
        self.assertEqual(s['settlements'],[])
        self.call('liquidity',bank='A',amount=1)
        self.call('schedule',minutes=1)
        s=self.call('tick',minutes=4)['state']
        self.assertEqual(s['settlements'][0]['minute'],6)
        self.assertEqual(s['banks'][0]['reserves'],0)
    def test_window_order(self):
        self.send('1',fault='timeout-credit')
        self.call('schedule',minutes=1)
        s=self.call('tick',minutes=2)['state']
        self.assertEqual(s['last_window']['status'],'blocked by reconciliation')
        self.assertFalse(s['transfers'][0]['settled'])
    def test_separate_statement(self):
        self.send('1')
        self.send('2')
        before=self.call('state')
        row=dict(ref='DEMO-1',amount=101)
        other=dict(ref='DEMO-3',amount=99)
        result=self.call('compare',rows=[row,other],currency='STN')['result']
        self.assertEqual({r['kind'] for r in result['issues']},{'unknown_debit','amount_mismatch','missing_statement'})
        self.call('compare',409,rows=[row,row],currency='STN')
        self.call('compare',422,rows=[row],currency='NGN')
        self.assertEqual(before,self.call('state'))
