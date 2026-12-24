"""Auth end-to-end integration and transport mocks; no real email or SMS sent."""
import http.cookiejar, io, json, os, socket, sqlite3, subprocess, sys, tempfile, time, unittest, urllib.error, urllib.request
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from authlinks import AuthLinks,LinkError

class AuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); root=Path(cls.tmp.name); cls.root=root
        with socket.socket() as s: s.bind(('127.0.0.1',0)); cls.port=s.getsockname()[1]
        cls.base=f'http://127.0.0.1:{cls.port}'
        cfg=root/'delivery.json';cfg.write_text('{"demo":true}')
        env=dict(os.environ,DATA_DIR=str(root/'data'),PORT=str(cls.port),PUBLIC_URL=cls.base,GUEST_CODE='TESTINVITE123',SESSION_SECRET='s'*64,FACE_SEARCH='0',AUTH_MODE='link',AUTH_CONFIG=str(cfg),MIN_FREE_MB='1')
        cls.log=(root/'log').open('wb');cls.p=subprocess.Popen([sys.executable,str(ROOT/'app.py')],env=env,stdout=cls.log,stderr=cls.log)
        cls.client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        for _ in range(50):
            try:urllib.request.urlopen(cls.base+'/health',timeout=1).close();break
            except:time.sleep(.1)
        else:raise RuntimeError('server did not start')
    @classmethod
    def tearDownClass(cls):
        cls.p.terminate();cls.p.wait(timeout=5);cls.log.close();cls.tmp.cleanup()
    def call(self,path,data=None,client=None,origin=None):
        req=urllib.request.Request(self.base+path,data=None if data is None else json.dumps(data).encode(),headers={'Content-Type':'application/json',**({'Origin':origin} if origin else {})})
        try:
            with (client or self.client).open(req,timeout=8) as r:return r.status,json.loads(r.read()),dict(r.headers)
        except urllib.error.HTTPError as e:return e.code,json.loads(e.read()),dict(e.headers)
    def test_flow(self):
        self.assertEqual(self.call('/api/list')[0],401)
        self.assertEqual(self.call('/api/login',{'code':'TESTINVITE123'})[0],403)
        self.assertEqual(self.call('/api/session')[1]['channels'],['email','sms'])
        d={'code':'WRONG','channel':'email','contact':'guest@example.com'}
        self.assertEqual(self.call('/api/request-link',d)[0],401)
        d['code']='TESTINVITE123'
        self.assertEqual(self.call('/api/request-link',d,origin='https://evil.example')[0],403)
        status,result,_=self.call('/api/request-link',d); self.assertEqual(status,200); self.assertFalse(result['sent']); t=result['demo_link'].split('#verify=')[1]
        self.assertEqual(self.call('/api/list')[0],401)
        status,result,headers=self.call('/api/verify',{'token':t});self.assertEqual(status,200);self.assertIn('HttpOnly',headers['Set-Cookie'])
        self.assertEqual(self.call('/api/list')[0],200)
        self.assertEqual(self.call('/api/verify',{'token':t})[0],401)
        self.assertEqual(self.call('/api/logout',{})[0],200)
        self.assertEqual(self.call('/api/list')[0],401)
        d={'code':'TESTINVITE123','channel':'sms','contact':'570 555 0199'}
        status,result,_=self.call('/api/request-link',d);self.assertEqual(status,200);t2=result['demo_link'].split('#verify=')[1]
        self.assertEqual(self.call('/api/request-link',d)[0],200) # newest invalidates prior token
        self.assertEqual(self.call('/api/verify',{'token':t2})[0],401)
        self.assertEqual(self.call('/api/request-link',d)[0],429)
        # No raw email, phone, or token stored in the database.
        with sqlite3.connect(self.root/'data/gallery.sqlite3') as c:
            dump='\n'.join(c.iterdump());self.assertNotIn('guest@example.com',dump);self.assertNotIn('5705550199',dump);self.assertNotIn(t,dump)
    def test_provider_dispatch(self):
        p=self.root/'provider.json';p.write_text(json.dumps({'email':{'host':'smtp.example.com','port':587,'mode':'starttls','username':'host@example.com','password':'test','from':'host@example.com'},'sms':{'account_sid':'AC'+'1'*32,'auth_token':'test','sender':'+15555550199'}}))
        path=self.root/'providers.sqlite';a=AuthLinks(lambda:sqlite3.connect(path),b'x'*64,'https://gallery.example.com',p)
        self.assertFalse(a.demo)
        with patch.object(a,'send_email') as send:
            self.assertEqual(a.request_link('email','someone@example.com'),{'sent':True}); send.assert_called_once();self.assertTrue(send.call_args.args[1].startswith('https://gallery.example.com/#verify='))
        with patch.object(a,'send_sms') as send:
            self.assertEqual(a.request_link('sms','5705550145'),{'sent':True});send.assert_called_once();self.assertEqual(send.call_args.args[0],'+15705550145')
        with patch.object(a,'send_email',side_effect=RuntimeError('secret')):
            with self.assertRaises(LinkError) as cm:a.request_link('email','other@example.com')
            self.assertEqual(cm.exception.status,502)
        with patch.object(a,'send_email') as send:
            a.request_link('email','expired@example.com'); expired=send.call_args.args[1].split('#verify=')[1]
        with sqlite3.connect(path) as c: c.execute('UPDATE auth_links SET expiration=0 WHERE digest=?',(a.digest(expired),))
        with self.assertRaises(LinkError) as cm:a.verify(expired)
        self.assertEqual(cm.exception.status,401)
        # Demo cannot activate on HTTPS external origin.
        p.write_text('{"demo":true}');secure=AuthLinks(lambda:sqlite3.connect(path),b'x'*64,'https://gallery.example.com',p);self.assertFalse(secure.demo);self.assertEqual(secure.channels,[])

if __name__=='__main__':unittest.main(verbosity=2)
