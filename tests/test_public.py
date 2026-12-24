"""HTTPS-origin application tests with fake SMTP; no real user data."""
import os, sys, json, tempfile, threading, unittest, http.client, io, importlib.util, subprocess
from pathlib import Path
from unittest.mock import patch
from PIL import Image
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

class PublicTest(unittest.TestCase):
    def test_public_startup_refuses_insecure_configuration(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            base=dict(os.environ,DATA_DIR=d,PORT="8787",PUBLIC_URL="https://gallery.example.com",AUTH_MODE="link",NOELTHAR_PUBLIC_MODE="1",GUEST_CODE="PRIVATE0123456789",SESSION_SECRET="a"*64,FACE_SEARCH="0",AUTH_CONFIG=str(Path(d)/"missing.json"))
            for override in ({"AUTH_MODE":"code"},{"PUBLIC_URL":"http://127.0.0.1:8787"},{"GUEST_CODE":"short123"},{}):
                r=subprocess.run([sys.executable,str(ROOT/"app.py")],env=dict(base,**override),capture_output=True,timeout=10)
                self.assertNotEqual(r.returncode,0)
                self.assertIn(b"Public mode requires",r.stderr)

    def test_privacy_and_mail_flow(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.dict(os.environ,dict(DATA_DIR=d,PORT="8787",PUBLIC_URL="https://gallery.example.com",AUTH_MODE="link",NOELTHAR_PUBLIC_MODE="1",GUEST_CODE="PRIVATE0123456789",SESSION_SECRET="a"*64,FACE_SEARCH="0",MIN_FREE_MB="1")):
                import app
                cfg=Path(d)/'mail.json'
                cfg.write_text(json.dumps({"email":{"host":"smtp.example.com","port":587,"mode":"starttls","username":"guest@example.com","password":"fake","from":"guest@example.com"}}))
                app.init()
                app.AUTH=app.AuthLinks(app.db,app.SECRET,app.PUBLIC_URL,cfg)
                srv=app.Server(("127.0.0.1",0),app.Handler)
                t=threading.Thread(target=srv.serve_forever,daemon=True);t.start()
                def req(path,data=None,cookie=None,origin=None):
                    c=http.client.HTTPConnection("127.0.0.1",srv.server_port,timeout=5)
                    headers={"Host":"gallery.example.com"}
                    if cookie: headers["Cookie"]=cookie
                    if origin: headers["Origin"]=origin
                    if isinstance(data,dict): data=json.dumps(data).encode();headers["Content-Type"]="application/json"
                    c.request("GET" if data is None else "POST",path,body=data,headers=headers)
                    r=c.getresponse(); result=(r.status,r.read(),dict(r.getheaders()));c.close();return result
                try:
                    self.assertEqual(req("/")[0],200)
                    for path in ("/api/list","/qr.png","/archive","/preview/"+"0"*32,"/download/"+"0"*32):
                        self.assertEqual(req(path)[0],401,path)
                    for path in ("/api/upload","/api/search"):
                        self.assertEqual(req(path,b"sample")[0],401,path)
                    self.assertEqual(req("/api/login",{"code":app.ACCESS})[0],403)
                    self.assertEqual(req("/api/verify",{"token":"a"*43})[0],401)
                    data={"code":app.ACCESS,"channel":"email","contact":"family@example.com"}
                    self.assertEqual(req("/api/request-link",data,origin="https://evil.example")[0],403)
                    self.assertEqual(req("/api/request-link",dict(data,code="WRONG"))[0],401)
                    with patch.object(app.AUTH,"send_email") as mail:
                        self.assertEqual(req("/api/request-link",data)[0],200)
                        mail.assert_called_once()
                        link=mail.call_args.args[1]
                        self.assertTrue(link.startswith("https://gallery.example.com/#verify="))
                    token=link.split("#verify=")[1]
                    self.assertEqual(req("/api/list")[0],401)
                    status,_,headers=req("/api/verify",{"token":token})
                    self.assertEqual(status,200)
                    cookie=headers["Set-Cookie"]
                    for flag in ("Secure","HttpOnly","SameSite=Lax"):self.assertIn(flag,cookie)
                    cookie=cookie.split(";")[0]
                    self.assertEqual(req("/api/verify",{"token":token})[0],401)
                    b=io.BytesIO();Image.new("RGB",(40,40)).save(b,format="JPEG")
                    status,res,_=req("/api/upload?name=test.jpg",b.getvalue(),cookie)
                    self.assertEqual(status,201)
                    pid=json.loads(res)["id"]
                    for path in ("/api/list","/preview/"+pid,"/download/"+pid,"/archive","/qr.png"):
                        status,_,headers=req(path)
                        self.assertEqual(status,401,path)
                        self.assertEqual(headers["Cache-Control"],"no-store")
                        status,_,headers=req(path,cookie=cookie)
                        self.assertEqual(status,503 if path=="/qr.png" and importlib.util.find_spec("qrcode") is None else 200,path)
                        self.assertEqual(headers["Cache-Control"],"no-store")
                    self.assertEqual(req("/api/list",cookie=cookie+"bad")[0],401)
                    app.PUBLIC_FAILURES.clear()
                    for i in range(30): self.assertEqual(req("/api/request-link",dict(data,code="bad"))[0],401)
                    self.assertEqual(req("/api/request-link",data)[0],429)
                finally:
                    srv.shutdown();srv.server_close();t.join()
