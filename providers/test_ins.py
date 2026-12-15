import unittest
try:
    from . import ins
except ImportError:
    import ins


class Insurance(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def send(self, slug='paystack', mode='success', path=None, method='POST', body=None):
        item = ins.CATALOG[slug]
        return ins.handle(slug, method, path or item['path'],
                          item['body'] if body is None else body,
                          {'authorization':'Bearer sim_only'}, mode, 'sim_123', self.state)

    def test_initialize_and_replay(self):
        code, result, event = self.send()
        self.assertEqual(code,200)
        self.assertEqual(event['event'],'charge.success')
        self.assertEqual(self.send()[0],400)
        key = result['data']['reference']
        row = self.send(method='GET',path='/transaction/verify/'+key+'?q=0')[1]['data']
        self.assertEqual(row,event['data'])
        self.assertEqual(row['amount'],120050)

    def test_debit(self):
        for mode,expected in [('pending','pending'),('decline','failed')]:
            body = dict(ins.CATALOG['paystack']['body'],authorization_code='AUTH_sim',reference=mode)
            code, result = self.send(mode=mode,path='/transaction/charge_authorization',body=body)
            self.assertEqual(result['data']['status'],expected)
            self.assertIsNone(result['data']['paid_at'])

    def test_amounts_and_auth(self):
        for amount in [True,0,-1,1.5,'200',2**54]:
            self.assertEqual(self.send(body=dict(ins.CATALOG['paystack']['body'],amount=amount))[0],400)
        self.assertEqual(ins.handle('paystack','POST','/',{},{},'success','id',{})[0],401)
        self.assertEqual(self.state,{})

    def test_bulk(self):
        self.assertEqual(self.send('opensearch',body={'ndjson':'{}'})[0],400)
        self.assertTrue(self.send('opensearch','decline')[1]['errors'])
        self.assertEqual(self.send('opensearch','pending')[0],429)
        self.assertFalse(self.state)
        self.assertEqual(self.send('opensearch')[1]['items'][0]['index']['status'],201)
        self.assertEqual(self.state,{'billing-events':1})

    def test_checkout(self):
        self.assertEqual(self.send('stripe','decline')[0],402)
        self.assertEqual(self.send('stripe','pending')[1]['payment_status'],'unpaid')
        code, session, event = self.send('stripe')
        key = session['id']
        paid = self.send('stripe',path='/v1/checkout/sessions/'+key,method='GET')[1]
        self.assertEqual(paid,event['data']['object'])
        self.assertEqual(paid['amount_total'],1900)
        self.assertEqual(paid['payment_status'],'paid')
        self.assertFalse(paid['livemode'])
