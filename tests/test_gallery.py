"""Integration smoke test: HTTP backend with a mocked rclone (no cloud credentials)."""
import io, json, os, socket, subprocess, sys, tempfile, time, unittest, zipfile, urllib.request, urllib.error, http.cookiejar
from pathlib import Path
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]

class GalleryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); root=Path(cls.tmp.name)
        cls.root=root
        with socket.socket() as s: s.bind(('127.0.0.1',0)); cls.port=s.getsockname()[1]
        cls.base=f'http://127.0.0.1:{cls.port}'
        fake=root/'rclone'; fake.write_text('#!/bin/sh\nset -eu\ncp "$2" "$FAKE_CLOUD/$(basename "$3")"\n'); fake.chmod(0o755)
        (root/'config').write_text('[noelthar]\n'); (root/'cloud').mkdir()
        env=dict(os.environ,DATA_DIR=str(root/'data'),PORT=str(cls.port),GUEST_CODE='TESTCODE123',SESSION_SECRET='a'*64,FACE_SEARCH='0',AUTH_MODE='code',MIN_FREE_MB='1',RCLONE_CONFIG=str(root/'config'),FAKE_CLOUD=str(root/'cloud'),PATH=str(root)+':'+os.environ['PATH'])
        cls.log=(root/'server.log').open('wb')
        cls.process=subprocess.Popen([sys.executable,str(ROOT/'app.py')],env=env,stdout=cls.log,stderr=cls.log)
        for i in range(50):
            try: urllib.request.urlopen(cls.base+'/health',timeout=1).close(); break
            except Exception: time.sleep(.1)
        else: raise RuntimeError('server failed to start')
        cls.client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    @classmethod
    def tearDownClass(cls):
        cls.process.terminate(); cls.process.wait(timeout=10); cls.log.close(); cls.tmp.cleanup()
    def req(self,path,data=None,headers=None,client=None):
        req=urllib.request.Request(self.base+path,data=data,headers=headers or {})
        try:
            with (client or self.client).open(req,timeout=8) as r:return r.status,r.read(),dict(r.headers)
        except urllib.error.HTTPError as e:return e.code,e.read(),dict(e.headers)
    def j(self,path,data=None,headers=None,client=None):
        status,body,_=self.req(path,data,headers,client); return status,json.loads(body)
    def test_end_to_end(self):
        self.assertEqual(self.req('/')[0],200)
        self.assertEqual(self.req('/api/list')[0],401)
        self.assertEqual(self.j('/api/login',b'{"code":"wrong"}')[0],401)
        self.assertEqual(self.j('/api/login',b'{"code":"TESTCODE123"}',{'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.j('/api/login',b'{"code":"TESTCODE123"}')[0],200)
        self.assertTrue(self.j('/api/session')[1]['logged'])
        f=io.BytesIO(); Image.new('RGB',(80,60),'red').save(f,format='JPEG'); original=f.getvalue()
        status,p=self.j('/api/upload?name=family.jpg',original); self.assertEqual(status,201); pid=p['id']
        status,p=self.j('/api/upload?name=other.jpg',original); self.assertEqual(status,200); self.assertTrue(p['duplicate']); self.assertEqual(p['id'],pid)
        self.assertEqual(self.req('/preview/'+pid)[0],200)
        status,body,headers=self.req('/download/'+pid); self.assertEqual(status,200); self.assertEqual(body,original); self.assertIn('attachment',headers['Content-Disposition'])
        self.assertEqual(self.req('/download/'+pid,client=urllib.request.build_opener())[0],401)
        status,archive,_=self.req('/archive?mode=all'); self.assertEqual(status,200)
        with zipfile.ZipFile(io.BytesIO(archive)) as z: self.assertEqual(z.read(z.namelist()[0]),original)
        self.assertEqual(self.req('/api/upload?name=bad.jpg',b'bad data')[0],400)
        self.assertEqual(self.req('/api/search',original,{'X-Consent':'yes'})[0],503)
        for _ in range(40):
            _,listing=self.j('/api/list')
            if listing['backed']==1: break
            time.sleep(.25)
        self.assertEqual(listing['backed'],1); self.assertEqual(len(listing['photos']),1)
        self.assertEqual(len(list((self.root/'cloud').iterdir())),1)
        self.assertEqual(next((self.root/'cloud').iterdir()).read_bytes(),original)
        self.assertEqual(self.j('/api/logout',b'')[0],200)
        self.assertEqual(self.req('/api/list')[0],401)

if __name__=='__main__':unittest.main(verbosity=2)
