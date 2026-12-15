import unittest
if __package__:
    from . import bank
else:
    import bank

class Banking(unittest.TestCase):
    def setUp(self):
        self.state={}
    def request(self,slug='nip',scenario='success',body=None,query=None,tenant='A'):
        profile=bank.CATALOG[slug]
        return bank.handle(slug,'GET' if query else 'POST',query or profile['path'],
                           profile['body'] if body is None else body,{'x-sim-tenant':tenant},
                           scenario,'sim-01',self.state)
    def test_pending_to_success(self):
        _,tx=self.request(scenario='pending')
        self.assertEqual(tx['responseCode'],'09')
        q='/v1/nip/tsq?sessionId='+tx['sessionId']
        self.assertEqual(self.request(query=q,tenant='B')[0],404)
        self.assertEqual(self.request(query=q)[1]['originalTransaction']['responseCode'],'00')
        self.assertEqual(self.request(query=q,scenario='decline')[1]['originalTransaction']['responseCode'],'00')
        self.assertEqual(self.request(query='/v1/nip/settlements')[1]['settlements'][0]['totalDebitsKobo'],125000)
    def test_decline(self):
        self.assertEqual(self.request(scenario='decline')[1]['responseCode'],'05')
        self.assertEqual(self.request(query='/v1/nip/settlements')[1]['total'],0)
    def test_bounds(self):
        for n in [0,-1,True,'100',1.5,2**63]:
            self.assertEqual(self.request(body=dict(bank.TRANSFER,amountKobo=n))[0],400)
    def test_mojaloop(self):
        self.assertEqual(self.request('mojaloop','decline')[2]['transferState'],'ABORTED')
        self.assertEqual(len(self.request('mojaloop')),2)
        self.assertEqual(self.request('mojaloop',body=dict(bank.CATALOG['mojaloop']['body'],amountKobo=1))[0],409)
    def test_rails(self):
        self.assertEqual(len(self.request('rails',query='/v1/rails/status')[1]['rails']),5)
        code,tx,event=self.request('rails')
        self.assertEqual(code,202)
        self.assertEqual(tx['sessionCode'],event['sessionCode'])
