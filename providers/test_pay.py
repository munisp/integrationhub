import unittest
try:
    from . import pay
except ImportError:
    import pay


class PayGateTests(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def call(self, slug, scenario='success', **changes):
        cfg = dict(pay.CATALOG[slug], **changes)
        return pay.handle(slug,cfg['method'],cfg['path'],cfg['body'],cfg['headers'],scenario,'sim_1',self.state)

    def test_success_and_wrong_method(self):
        for slug in pay.CATALOG:
            with self.subTest(slug=slug):
                self.assertEqual(self.call(slug)[0],200)
                self.assertEqual(self.call(slug,method='PUT')[0],404)

    def test_no_auth(self):
        for slug in ('mpesa','stripe','vtpass','youverify'):
            self.assertEqual(self.call(slug,headers={})[0],401)
        self.assertEqual(self.call('termii',body={})[0],401)

    def test_stripe_retrieve_decline(self):
        _, pi, event = self.call('stripe','decline')
        self.assertEqual(event['type'],'payment_intent.payment_failed')
        self.assertEqual(pi['last_payment_error']['code'],'card_declined')
        self.assertEqual(self.call('stripe',method='GET',path=pay.PI+'/'+pi['id']),(200,pi))
        self.assertEqual(self.call('stripe',method='GET',path=pay.PI+'/pi_unknown')[0],404)
        self.assertEqual(self.call('stripe','pending')[1]['status'],'processing')

    def test_stripe_replay_conflict(self):
        headers = dict(pay.CATALOG['stripe']['headers'], **{'idempotency-key':'sim-key'})
        first = self.call('stripe',headers=headers)
        self.assertEqual(self.call('stripe',headers=headers),first[:2])
        self.assertEqual(self.call('stripe',headers=headers,body=dict(amount='123',currency='usd'))[0],409)

    def test_non_numeric(self):
        for amount in (True,None,-1,0,'1.2','NaN',[]):
            self.assertEqual(self.call('stripe',body=dict(amount=amount,currency='usd'))[0],400)

    def test_mpesa(self):
        token=self.call('mpesa',method='GET',path=pay.OAUTH,headers={'authorization':pay.BASIC})
        self.assertEqual(token[1]['access_token'],'sim')
        for mode, expected in [('success',0),('decline',1032)]:
            _, ack, cb=self.call('mpesa',mode)
            result=cb['Body']['stkCallback']
            self.assertEqual(result['CheckoutRequestID'],ack['CheckoutRequestID'])
            self.assertEqual(result['ResultCode'],expected)
            self.assertEqual('CallbackMetadata' in result,expected==0)
        self.assertEqual(len(self.call('mpesa','pending')),2)

    def test_vtpass(self):
        for mode, status in [('success','delivered'),('pending','pending'),('decline','failed')]:
            _, payload=self.call('vtpass',mode)
            self.assertEqual(payload['content']['transactions']['status'],status)
            self.assertEqual(payload['code']=='000',mode=='success')

    def test_consent_and_failures(self):
        self.assertEqual(self.call('youverify',body={'id':'sim','isSubjectConsent':'false'})[0],400)
        for mode in ('pending','decline'):
            self.assertFalse(self.call('youverify',mode,path=pay.ID+'nin')[1]['success'])
            self.assertGreaterEqual(self.call('termii',mode)[0],400)
            self.assertGreaterEqual(self.call('fx',mode)[0],400)
        self.assertFalse(self.state)


if __name__ == '__main__':
    unittest.main()
