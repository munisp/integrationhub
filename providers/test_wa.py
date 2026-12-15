import unittest
try:
    from .wa import CATALOG, FLOWS, handle
except ImportError:
    from wa import CATALOG, FLOWS, handle

def call(p, mode='success', state=None, **kwargs):
    spec = CATALOG[p]
    return handle(p, kwargs.get('method',spec['method']), kwargs.get('path',spec['path']),
                  kwargs.get('body',spec['body']), {},mode,'sim-001',{} if state is None else state)

class WhatsAppTests(unittest.TestCase):
    def test_routes(self):
        for p in CATALOG:
            with self.subTest(p=p):
                self.assertIn(call(p)[0],[200,201])
                self.assertEqual(call(p,path='/other')[0],404)
                if p!='fx':
                    self.assertEqual(call(p,body={})[0],400)
                self.assertEqual(len(call(p,'pending')),2)

    def test_credit(self):
        for p in ('crc','creditregistry'):
            self.assertEqual(call(p,'pending')[0],202)
            self.assertEqual(call(p,'decline')[0],422)
        self.assertEqual(call('fx')[1]['rate'],'24.50000000')
        self.assertEqual(call('fx',path='/rates/USD:STN')[0],404)
        self.assertEqual(call('telegram','pending')[0],429)

    def test_messages(self):
        self.assertEqual(call('meta')[2]['entry'][0]['changes'][0]['value']['statuses'][0]['status'],'delivered')
        self.assertEqual(call('twilio')[2]['MessageStatus'],'delivered')
        self.assertEqual(call('africastalking','decline')[1]['SMSMessageData']['Recipients'][0]['status'],'Rejected')
        for p in ('meta','resend','twilio'):
            self.assertEqual(call(p,'decline')[0],400)

    def test_transaction_integrity(self):
        for p, (_,_,amount,_,_) in FLOWS.items():
            with self.subTest(p=p):
                state={}
                self.assertEqual(len(call(p,state=state)),3)
                for n,status in [(0,400),('NaN',400),('100.001',400),(8,409)]:
                    self.assertEqual(call(p,state=state,body={**CATALOG[p]['body'],amount:n})[0],status)

    def test_pending_reconciliation(self):
        state={}
        path='/transaction/verify/sim-wa-01'
        def get(mode):
            return call('paystack',mode,state,path=path,method='GET',body={})
        self.assertEqual(get('success')[0],404)
        call('paystack','pending',state)
        for scenario,expected in [('pending','pending'),('success','success'),('decline','failed')]:
            result=get(scenario)
            self.assertEqual(len(result),2)
            self.assertEqual(result[1]['data']['status'],expected)
            self.assertEqual(result[1]['data']['amount'],20000)
