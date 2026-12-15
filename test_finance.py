"""Financial invariants checked through the public loopback API only."""
import http.client
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from server import Hub, serve, REGISTRY


def index(state, table):
    return {item['id']: item for item in state[table]}


def balances(state):
    return {key: item['balance'] for key, item in index(state, 'accounts').items()}


class TestFinance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hub = Hub()
        cls.server = serve(cls.hub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.hub.close()

    def setUp(self):
        self.reset()
        self.unit = REGISTRY['ST']['amount']

    def request(self, action, market='ST', reject=False, **fields):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        route = 'api/clear' if action == 'clear' else 'finance/' + action
        try:
            method = 'GET' if action == 'state' else 'POST'
            conn.request(method, '/m/' + market + '/' + route,
                         json.dumps(fields) if method == 'POST' else None,
                         {'Content-Type': 'application/json'})
            response = conn.getresponse()
            result = json.loads(response.read())
        finally:
            conn.close()
        if reject:
            self.assertIn(response.status, [400, 403, 404, 409, 422], result.get('error', action))
            self.assertTrue(result.get('error'))
        else:
            self.assertEqual(response.status, 200, (action, result.get('error')))
        return result

    def reset(self, code='ST'):
        self.request('clear', market=code, confirm='CLEAR SIMULATION')

    def pay(self, ref='DEMO-X', amount=500, source='A1', target='B1', fault='success', **args):
        return self.request('transfer', ref=ref, amount=amount, source=source, target=target, fault=fault, **args)

    def invariants(self, state):
        self.assertEqual(sum(b['position'] for b in state['banks']), 0)
        for item in state['accounts']:
            self.assertGreaterEqual(item['held'], 0)
            self.assertGreaterEqual(item['available'], 0)
            self.assertEqual(item['balance'], item['held'] + item['available'])
        for pair in state['journal']:
            self.assertGreater(pair['amount'], 0)
            self.assertIs(type(pair['amount']), int)
            self.assertNotEqual(pair['debit'], pair['credit'])

    def test_each_market_posts_once_and_isolated(self):
        for market, settings in REGISTRY.items():
            with self.subTest(market=market):
                self.reset(market)
                before = self.request('state', market)
                self.assertEqual(before['mode'], 'simulation')
                self.assertEqual(before['market'], market)
                self.assertEqual(before['currency'], settings['currency'])
                self.assertEqual(before['digits'], settings['digits'])
                expected = balances(before)
                unit = settings['amount']
                self.assertEqual(expected['A1'], unit * 10)
                self.assertEqual(index(before,'banks')['A']['reserves'], unit * 5)
                self.pay(amount=unit, market=market)
                state = self.request('state', market)
                expected['A1'] -= unit
                expected['B1'] += unit
                self.assertEqual(balances(state), expected)
                self.assertEqual(len(state['transfers']), 1)
                self.assertGreaterEqual(len(state['journal']), len(before['journal']) + 2)
                self.invariants(state)
        self.reset()
        self.assertEqual(len(self.request('state','SN')['transfers']), 1)
        self.request('state','LAB',reject=True)

    def test_concurrent_duplicate_and_conflict(self):
        before = balances(self.request('state'))
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(lambda _: self.pay(fault='duplicate-event'), range(5)))
        self.pay(amount=600, fault='duplicate-event', reject=True)
        before['A1'] -= 500
        before['B1'] += 500
        after = self.request('state')
        self.assertEqual(balances(after), before)
        self.assertEqual(len(after['transfers']), 1)
        self.invariants(after)

    def test_invalid_and_insufficient(self):
        before = self.request('state')
        for amount in [0, -1, 1.1, True, '500', self.unit * 10 + 1]:
            self.pay(amount=amount, reject=True)
        self.pay(target='A1',reject=True)
        self.pay(ref='123',reject=True)
        self.assertEqual(self.request('state')['journal'], before['journal'])
        self.assertEqual(balances(self.request('state')), balances(before))

    def test_decline(self):
        before = balances(self.request('state'))
        state = self.pay(fault='decline')['state']
        self.assertEqual(state['transfers'][0]['status'], 'failed')
        self.assertEqual(balances(state), before)
        self.assertEqual(index(state,'accounts')['A1']['held'], 0)

    def test_recovery_outcomes(self):
        for fault, final in [('lost-reply','credited'), ('timeout-credit','credited'), ('timeout-fail','failed')]:
            with self.subTest(fault=fault):
                self.reset()
                before = balances(self.request('state'))
                response = self.pay(fault=fault)
                if fault == 'lost-reply':
                    self.assertEqual(response['result']['outcome'], 'unknown')
                pending = response['state']
                self.assertEqual(pending['transfers'][0]['status'],'pending')
                self.assertEqual(index(pending,'accounts')['A1']['held'],500)
                self.pay(fault=fault)
                self.request('tick',minutes=2)
                self.request('recover')
                state = self.request('recover')['state']
                self.assertEqual(len(state['transfers']),1)
                self.assertEqual(state['transfers'][0]['status'],final)
                self.assertEqual(index(state,'accounts')['A1']['held'],0)
                if final == 'credited':
                    before['A1'] -= 500
                    before['B1'] += 500
                self.assertEqual(balances(state),before)
                self.invariants(state)

    def test_uncertain_is_not_a_refund(self):
        self.pay(fault='unknown')
        state = self.request('tick',minutes=20)['state']
        self.assertEqual(state['transfers'][0]['status'],'pending')
        self.assertEqual(index(state,'accounts')['A1']['held'],500)
        self.pay(ref='DEMO-2',amount=self.unit*10,reject=True)
        self.request('resolve',ref='DEMO-X',outcome='failed')
        after=self.request('recover')['state']
        self.assertEqual(index(after,'accounts')['A1']['available'],self.unit*10)

    def test_netting_and_finality(self):
        self.pay(amount=500)
        self.pay(ref='DEMO-Y',source='B1',target='A1',amount=200)
        a = self.request('state')
        self.assertEqual(index(a,'banks')['A']['position'],-300)
        settled=self.request('settle')['state']
        self.assertEqual(settled['settlements'][0]['net']['A'],-300)
        self.assertEqual(settled['settlements'][0]['net']['B'],300)
        self.assertTrue(all(t['settled'] for t in settled['transfers']))
        self.assertEqual(index(settled,'banks')['A']['reserves'],self.unit*5-300)
        self.assertEqual(index(settled,'banks')['B']['reserves'],self.unit*5+300)
        self.assertEqual(balances(a),balances(settled))
        self.request('reverse',ref='DEMO-X',reject=True)
        self.invariants(settled)

    def test_reversal(self):
        before = self.request('state')
        self.pay()
        state = self.request('reverse',ref='DEMO-X')['state']
        self.assertEqual(state['transfers'][0]['status'],'reversed')
        self.assertEqual(balances(state),balances(before))
        self.assertTrue(all(b['position']==0 for b in state['banks']))
        self.assertGreater(len(state['journal']), len(before['journal']))
        self.invariants(state)

    def test_liquidity_rollback(self):
        self.pay(amount=self.unit*6)
        before = self.request('state')
        self.request('settle',reject=True)
        after = self.request('state')
        for field in ('banks','accounts','journal','transfers','settlements'):
            self.assertEqual(before[field],after[field])
        self.request('liquidity',bank='A',amount=self.unit)
        settled=self.request('settle')['state']
        self.assertEqual(index(settled,'banks')['A']['reserves'],0)
        self.invariants(settled)

    def test_statement_discrepancies(self):
        for fault in ['missing-statement','amount-mismatch']:
            with self.subTest(fault=fault):
                self.reset()
                self.pay(fault=fault)
                state=self.request('reconcile')['state']
                self.assertEqual(state['reconciliation']['status'],'mismatch')
                self.assertIn('DEMO-X',[issue['ref'] for issue in state['reconciliation']['issues']])
                self.request('repair',ref='DEMO-X')
                refreshed=self.request('reconcile')['state']
                self.assertEqual(refreshed['reconciliation']['status'],'clean')
                self.assertEqual(balances(state),balances(refreshed))

    def test_consent(self):
        args=dict(account='A1',client='wa',scope='balance')
        for minutes in [0,1441]:
            self.request('consent',minutes=minutes,reject=True,**args)
        for action in ['revoke','tick']:
            state=self.request('consent',minutes=2,**args)['state']
            grant=next(g for g in state['grants'] if g['status']=='active')
            key=grant['id']
            self.request('read',id=key,client='pay',scope='balance',reject=True)
            self.request('read',id=key,client='wa',scope='history',reject=True)
            view=self.request('read',id=key,client='wa',scope='balance')['result']
            self.assertNotIn('history', view)
            self.assertNotIn('transfers', view)
            if action=='revoke':
                self.request('revoke',id=key)
            else:
                self.request('tick',minutes=2)
            self.request('read',id=key,client='wa',scope='balance',reject=True)

    def test_outage_during_inquiry(self):
        self.pay(fault='lost-reply')
        self.request('availability',bank='B',online=False)
        self.pay(ref='DEMO-OTHER',reject=True)
        stalled=self.request('tick',minutes=10)['state']
        self.assertEqual(stalled['transfers'][0]['status'],'pending')
        self.request('settle',reject=True)
        self.request('availability',bank='B',online=True)
        recovered=self.request('recover')['state']
        self.assertEqual(len(recovered['transfers']),1)
        self.assertEqual(recovered['transfers'][0]['status'],'credited')
        self.assertEqual(recovered['reconciliation']['matched'],1)

    def test_partial_posting_rollback(self):
        # A can receive, but B cannot settle. Roll back any tentative A posting.
        self.pay(source='B1',target='A1',amount=self.unit*6)
        before=self.request('state')
        self.request('settle',reject=True)
        after=self.request('state')
        self.assertEqual(before['journal'],after['journal'])
        self.assertEqual(before['banks'],after['banks'])

    def test_custom_account_and_history_scope(self):
        key=self.request('account',bank='A',name='Demo 4',amount=999)['result']['id']
        self.pay(source=key,target='A1',reject=True)
        self.pay(source=key,amount=222,ref='DEMO-OWN')
        self.pay(source='A1',amount=222,ref='DEMO-OTHER')
        grant=self.request('consent',account=key,client='ins',scope='history',minutes=20)['result']['id']
        view=self.request('read',id=grant,client='ins',scope='history')['result']
        self.assertNotIn('balance',view)
        self.assertEqual([t['ref'] for t in view['history']],['DEMO-OWN'])
        self.assertEqual(balances(self.request('state'))[key],777)
        self.request('read',market='SN',id=grant,client='ins',scope='history',reject=True)
        self.reset()
        self.request('read',id=grant,client='ins',scope='history',reject=True)

    def test_pending_survives_restart(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            for attempt in range(2):
                hub=Hub(folder)
                self.server=serve(hub)
                threading.Thread(target=self.server.serve_forever,daemon=True).start()
                try:
                    if attempt==0:
                        self.pay(fault='lost-reply')
                    else:
                        before=self.request('state')
                        self.assertEqual(index(before,'accounts')['A1']['held'],500)
                        self.pay(fault='lost-reply')
                        recovered=self.request('tick',minutes=2)['state']
                        self.assertEqual(len(recovered['transfers']),1)
                        self.assertEqual(balances(recovered)['B1'],10*self.unit+500)
                        self.assertEqual(recovered['reconciliation']['status'],'clean')
                finally:
                    self.server.shutdown()
                    self.server.server_close()
                    hub.close()
                    del self.server
