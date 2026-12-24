"""NOELTHAR private event gallery, standard-library HTTP service."""
import base64, datetime as dt, hashlib, hmac, io, json, mimetypes, os, re, secrets, shutil, sqlite3, subprocess, threading, time, uuid, zipfile
from pathlib import Path
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, quote
from http.cookies import SimpleCookie
from PIL import Image, ImageOps, UnidentifiedImageError
from authlinks import AuthLinks, LinkError
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass
try:
    import cv2
    import numpy as np
    cv2.setNumThreads(2)
except ImportError:
    cv2 = np = None

DATA = Path(os.getenv('DATA_DIR','data')).resolve()
FILES, PREVIEWS = DATA/'originals', DATA/'previews'
for p in (DATA, FILES, PREVIEWS): p.mkdir(parents=True, exist_ok=True)
DB = DATA/'gallery.sqlite3'
WEB = Path(__file__).resolve().parent/'web'
MODELS = Path(os.getenv('MODELS_DIR','models'))
ACCESS = os.environ.get('GUEST_CODE','')
SECRET = os.environ.get('SESSION_SECRET','').encode()
PORT = int(os.environ.get('PORT','8787'))
PUBLIC_URL = os.environ.get('PUBLIC_URL',f'http://127.0.0.1:{PORT}')
EVENT = os.environ.get('EVENT_NAME','Nochebuena 2026')
AUTH_MODE = os.getenv('AUTH_MODE','link')
PUBLIC_MODE = os.getenv('NOELTHAR_PUBLIC_MODE','0') == '1'
AUTH_CONFIG = os.getenv('AUTH_CONFIG','secrets/delivery.json')
AUTH = None
SECURE_COOKIE = urlsplit(PUBLIC_URL).scheme=='https'
DRIVE = os.environ.get('DRIVE_REMOTE','noelthar:NOELTHAR/Nochebuena-2026/Originales')
CONFIG = Path(os.environ.get('RCLONE_CONFIG','rclone/rclone.conf'))
FACE_ON = os.environ.get('FACE_SEARCH','0') == '1'
FACE_UNTIL = os.environ.get('FACE_UNTIL','2027-01-24')
MAX_FILE = 100*1024**2
MAX_SELFIE = 20*1024**2
MAX_TOTAL = int(os.getenv('MAX_TOTAL_GB','20'))*1024**3
MIN_FREE = int(os.getenv('MIN_FREE_MB','5120'))*1024**2
Image.MAX_IMAGE_PIXELS = 50_000_000
IMG = {'JPEG':('.jpg','image/jpeg'),'PNG':('.png','image/png'),'WEBP':('.webp','image/webp'),'HEIF':('.heic','image/heic'),'HEIC':('.heic','image/heic'),'AVIF':('.avif','image/avif'),'GIF':('.gif','image/gif')}
LOCK = threading.Lock()
SEARCH_LOCK = threading.Lock()
ARCHIVE_LOCK = threading.Lock()
UPLOAD_SLOTS = threading.BoundedSemaphore(3)
RATE_LOCK = threading.Lock()
FAILURES = {}
PUBLIC_FAILURES = []
FACE_CACHE = {} # volatile: photo ID -> list of normalized vectors; no names or selfie files
FACE_STATUS = 'disabled'
DRIVE_STATUS = 'not_configured'
STOP = threading.Event()


def db():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory=sqlite3.Row
    return c


def init():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('''CREATE TABLE IF NOT EXISTS photos(
          id TEXT PRIMARY KEY, filename TEXT NOT NULL, stored TEXT NOT NULL, kind TEXT NOT NULL,
          mime TEXT NOT NULL, size INTEGER NOT NULL, added INTEGER NOT NULL,
          digest TEXT NOT NULL UNIQUE, backed INTEGER NOT NULL DEFAULT 0)''')
    # Discard only incomplete uploads, not completed originals.
    for p in FILES.glob('*.part'):
        try: p.unlink()
        except OSError: pass


def timestamp(): return int(time.time())
def rowdict(r):
    return {k:r[k] for k in ('id','filename','kind','size','added','backed')}
def fsafe(value):
    value = Path(value.replace('\\','/')).name
    value = ''.join(c for c in value if c.isprintable() and c not in '\r\n')
    return value[:160] or 'recuerdo'


def image_open(path_or_bytes):
    with Image.open(path_or_bytes) as src:
        fmt = src.format
        if fmt not in IMG: raise ValueError('Formato de imagen no compatible.')
        if src.width*src.height > 50_000_000: raise ValueError('Imagen demasiado grande.')
        src.load()
        im = ImageOps.exif_transpose(src).convert('RGB')
        im.thumbnail((1600,1600),Image.Resampling.LANCZOS)
        return fmt, im


def classify(path):
    try:
        fmt, im = image_open(path)
        ext,mime=IMG[fmt]
        return 'photo',ext,mime,im
    except (UnidentifiedImageError, OSError):
        with path.open('rb') as f: head=f.read(64)
        if len(head)>=12 and head[4:8]==b'ftyp':
            # HEIC/AVIF are images, never treat them as movies when decode fails.
            if head[8:12] in (b'heic',b'heix',b'mif1',b'avif',b'hevc',b'hevx',b'msf1'):
                raise ValueError('No se pudo leer esta imagen HEIC/AVIF.')
            ext = '.mov' if head[8:12]==b'qt  ' else '.mp4'
            return 'video',ext,'video/quicktime' if ext=='.mov' else 'video/mp4',None
        if head.startswith(b'\x1a\x45\xdf\xa3'): return 'video','.webm','video/webm',None
        raise ValueError('Archivo inválido. Usa JPG, PNG, HEIC, WEBP, GIF, MP4, MOV o WEBM.')


def face_active():
    return FACE_ON and dt.datetime.now(dt.timezone.utc).date().isoformat() <= FACE_UNTIL


class FaceEngine:
    def __init__(self):
        if cv2 is None: raise RuntimeError('OpenCV no instalado.')
        self.detector=cv2.FaceDetectorYN.create(str(MODELS/'yunet.onnx'),'',(320,320),0.9,0.3,5000)
        self.recognizer=cv2.FaceRecognizerSF.create(str(MODELS/'sface.onnx'),'')
        self.lock=threading.Lock()
    def features(self, im):
        im=im.copy(); im.thumbnail((1024,1024),Image.Resampling.LANCZOS)
        arr=cv2.cvtColor(np.asarray(im),cv2.COLOR_RGB2BGR)
        if min(arr.shape[:2])<40: return []
        with self.lock:
            self.detector.setInputSize((arr.shape[1],arr.shape[0]))
            _, faces=self.detector.detect(arr)
            result=[]
            for face in ([] if faces is None else faces):
                if min(face[2],face[3]) < 45: continue
                feat=self.recognizer.feature(self.recognizer.alignCrop(arr,face)).reshape(-1)
                norm=float(np.linalg.norm(feat))
                if norm>0: result.append(feat/norm)
            return result

ENGINE=None

def index_worker():
    global ENGINE, FACE_STATUS
    if not face_active(): return
    FACE_STATUS='loading'
    try:
        ENGINE=FaceEngine()
        FACE_STATUS='ready'
    except Exception as e:
        print('Face search unavailable:',type(e).__name__,flush=True); FACE_STATUS='unavailable'; return
    while not STOP.wait(1):
        if not face_active():
            with LOCK: FACE_CACHE.clear()
            FACE_STATUS='expired'; ENGINE=None; return
        with db() as c: rows=c.execute("SELECT id FROM photos WHERE kind='photo' ORDER BY added").fetchall()
        with LOCK: pending=[r['id'] for r in rows if r['id'] not in FACE_CACHE]
        for pid in pending[:10]:
            if not face_active(): break
            try:
                with Image.open(PREVIEWS/(pid+'.jpg')) as src: im=src.convert('RGB')
                features=ENGINE.features(im)
            except Exception as e:
                print('Index failed',pid,type(e).__name__,flush=True); features=[]
            with LOCK: FACE_CACHE[pid]=features


def drive_worker():
    global DRIVE_STATUS
    delay=1
    while not STOP.wait(delay):
        if not CONFIG.exists() or not CONFIG.stat().st_size:
            DRIVE_STATUS='not_configured'; delay=15; continue
        with db() as c: r=c.execute('SELECT id,stored FROM photos WHERE backed=0 ORDER BY added LIMIT 1').fetchone()
        if not r: DRIVE_STATUS='ready'; delay=8; continue
        DRIVE_STATUS='copying'
        try:
            cmd=['rclone','copyto',str(FILES/r['stored']),DRIVE.rstrip('/')+'/'+r['stored'],'--config',str(CONFIG),'--checksum','--retries','2','--low-level-retries','3','--timeout','90s','--contimeout','15s','--stats','0']
            result=subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=360)
            if result.returncode: raise RuntimeError('rclone copy failed')
            with db() as c: c.execute('UPDATE photos SET backed=1 WHERE id=?',(r['id'],))
            DRIVE_STATUS='ready'; delay=0.2
        except Exception as e:
            print('Drive retry:',type(e).__name__,flush=True); DRIVE_STATUS='retrying'; delay=30


def valid_token(token):
    try:
        expiry,nonce,account,sig=token.split('.')
        message=f'{expiry}.{nonce}.{account}'.encode()
        valid=hmac.new(SECRET,message,hashlib.sha256).hexdigest()
        if int(expiry)<=timestamp() or not hmac.compare_digest(sig,valid): return False
        if AUTH_MODE=='link':
            if not re.fullmatch(r'[a-f0-9]{64}',account): return False
            with db() as c: return c.execute('SELECT 1 FROM auth_accounts WHERE account=?',(account,)).fetchone() is not None
        return AUTH_MODE=='code' and account=='local'
    except (ValueError,TypeError): return False


def token(account='local'):
    m=f'{timestamp()+7*86400}.{secrets.token_hex(16)}.{account}'
    return m+'.'+hmac.new(SECRET,m.encode(),hashlib.sha256).hexdigest()

def cookie(value,age=604800):
    return f'noel_session={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}'+('; Secure' if SECURE_COOKIE else '')


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='Noelthar/1.1-public'
    def setup(self):
        super().setup(); self.connection.settimeout(45)
    def log_message(self, fmt,*args): pass
    def header_base(self, content_type, length, status=200, extra=()):
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(length))
        self.send_header('Cache-Control','no-store')
        self.close_connection=True
        if not any(k.lower()=='connection' for k,v in extra): self.send_header('Connection','close')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k,v in extra: self.send_header(k,v)
        self.end_headers()
    def send_bytes(self,b,ctype,status=200,extra=()):
        self.header_base(ctype,len(b),status,extra)
        if self.command!='HEAD': self.wfile.write(b)
    def json(self,obj,status=200,extra=()): self.send_bytes(json.dumps(obj,ensure_ascii=False).encode(),'application/json; charset=utf-8',status,extra)
    def authenticated(self):
        try:
            c=SimpleCookie(self.headers.get('Cookie',''))
            return 'noel_session' in c and valid_token(c['noel_session'].value)
        except Exception: return False
    def authorize(self):
        if self.authenticated(): return True
        self.json({'error':'Inicia sesión.'},401); return False
    def host_allowed(self):
        return self.headers.get('Host','').lower() in (urlsplit(PUBLIC_URL).netloc.lower(), f'127.0.0.1:{PORT}', f'localhost:{PORT}')
    def same_origin(self):
        if not self.host_allowed(): return False
        origin=self.headers.get('Origin')
        if not origin: return self.headers.get('Sec-Fetch-Site','same-origin') in ('same-origin','none')
        try: return urlsplit(origin).netloc.lower() == self.headers.get('Host','').lower() and urlsplit(origin).scheme == urlsplit(PUBLIC_URL).scheme
        except ValueError: return False
    def length(self, maxsize):
        if self.headers.get_all('Transfer-Encoding') or len(self.headers.get_all('Content-Length', []))!=1: raise ValueError('Transferencia no compatible.')
        try: n=int(self.headers.get('Content-Length','-1'))
        except ValueError: raise ValueError('Tamaño inválido.')
        if n<0 or n>maxsize: raise ValueError('Archivo demasiado grande o inválido.')
        return n
    def read_bytes(self,maxsize):
        n=self.length(maxsize); data=self.rfile.read(n)
        if len(data)!=n: raise ValueError('Transferencia incompleta.')
        return data
    def fail(self,message,status=400):
        self.close_connection=True
        self.json({'error':message},status, [('Connection','close')])
    def do_HEAD(self): self.do_GET()
    def do_GET(self):
        try: self.get()
        except (BrokenPipeError,ConnectionResetError,TimeoutError): pass
        except Exception as e:
            print('GET:',type(e).__name__,flush=True)
            self.fail('Error interno.',500)
    def get(self):
        u=urlsplit(self.path); p=u.path
        if p!='/health' and not self.host_allowed(): return self.fail('Host no permitido.',403)
        if p=='/health': return self.json({'ok':True})
        static={'/':'index.html','/style.css':'style.css','/app.js':'app.js'}
        if p in static:
            file=WEB/static[p]
            return self.send_bytes(file.read_bytes(),mimetypes.guess_type(file)[0]+'; charset=utf-8')
        if p=='/api/session': return self.json({'logged':self.authenticated(),'event':EVENT,'auth_mode':AUTH_MODE,'channels':AUTH.channels if AUTH else [],'demo':AUTH.demo if AUTH else False})
        if not self.authorize(): return
        if p=='/api/list':
            with db() as c: rows=c.execute('SELECT * FROM photos ORDER BY added DESC,id DESC').fetchall()
            photos=[rowdict(x) for x in rows]
            with LOCK: indexed=len(FACE_CACHE)
            return self.json({'photos':photos,'event':EVENT,'drive':DRIVE_STATUS,'backed':sum(x['backed'] for x in photos),'face':FACE_STATUS if face_active() else 'disabled','indexed':indexed,'image_count':sum(x['kind']=='photo' for x in photos),'url':PUBLIC_URL})
        if p=='/archive': return self.archive(u)
        if p=='/qr.png':
            try:
                import qrcode
                b=io.BytesIO(); qrcode.make(PUBLIC_URL.rstrip('/')+'/#invite='+quote(ACCESS,safe='')).save(b,format='PNG')
                return self.send_bytes(b.getvalue(),'image/png')
            except ImportError: return self.fail('QR no disponible.',503)
        match=re.fullmatch(r'/(preview|download)/([a-f0-9]{32})',p)
        if match:
            purpose,pid=match.groups()
            with db() as c: r=c.execute('SELECT * FROM photos WHERE id=?',(pid,)).fetchone()
            if not r: return self.fail('No encontrado.',404)
            if purpose=='preview':
                f=PREVIEWS/(pid+'.jpg')
                if not f.exists(): return self.fail('Vista previa no disponible.',404)
                return self.send_bytes(f.read_bytes(),'image/jpeg')
            f=FILES/r['stored']
            if not f.exists(): return self.fail('Original no disponible localmente.',404)
            name=quote(r['filename'],safe='')
            self.header_base('application/octet-stream',f.stat().st_size,200,[('Content-Disposition',f"attachment; filename*=UTF-8''{name}")])
            if self.command!='HEAD':
                with f.open('rb') as src: shutil.copyfileobj(src,self.wfile,1024*256)
            return
        return self.fail('No encontrado.',404)
    def archive(self,u):
        if not ARCHIVE_LOCK.acquire(blocking=False): return self.fail('Hay otra descarga ZIP en curso. Intenta de nuevo.',503)
        try:
            params=parse_qs(u.query); mode=params.get('mode',['all'])[0]
            with db() as c: rows=c.execute('SELECT * FROM photos ORDER BY added DESC').fetchall()
            if mode=='matches':
                ids=set(params.get('ids',[''])[0].split(','))
                if len(ids)>1000: return self.fail('Demasiadas coincidencias para un ZIP.',400)
                rows=[r for r in rows if r['id'] in ids]
            elif mode in ('photo','video'): rows=[r for r in rows if r['kind']==mode]
            elif mode!='all': return self.fail('Filtro inválido.')
            rows=[r for r in rows if (FILES/r['stored']).is_file()]
            if not rows: return self.fail('No hay archivos para descargar.',404)
            self.close_connection=True
            self.send_response(200)
            self.send_header('Content-Type','application/zip')
            self.send_header('Content-Disposition','attachment; filename="NOELTHAR-Recuerdos.zip"')
            self.send_header('Cache-Control','no-store'); self.send_header('Connection','close')
            self.send_header('X-Content-Type-Options','nosniff'); self.end_headers()
            if self.command!='HEAD':
                # ZipFile supports unseekable streams and ZIP64; no large local temp archive.
                with zipfile.ZipFile(self.wfile,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as archive:
                    for r in rows: archive.write(FILES/r['stored'],arcname=r['stored'])
        finally: ARCHIVE_LOCK.release()
    def do_POST(self):
        try: self.post()
        except (BrokenPipeError,ConnectionResetError,TimeoutError): self.close_connection=True
        except LinkError as e: self.fail(str(e),e.status)
        except (ValueError,Image.DecompressionBombError) as e: self.fail(str(e) if isinstance(e,ValueError) else 'Imagen demasiado grande.')
        except Exception as e:
            print('POST:',type(e).__name__,flush=True); self.fail('Error interno.',500)
    def check_invite(self,code):
        ip=self.client_address[0]; now=time.monotonic()
        correct=hmac.compare_digest(code.encode(),ACCESS.encode())
        with RATE_LOCK:
            if PUBLIC_MODE:
                # A tunnel may share one origin IP; never trust client-supplied IP headers.
                # Only incorrect codes count; successful registration does not reset the window.
                PUBLIC_FAILURES[:]=[x for x in PUBLIC_FAILURES if now-x<300]
                if len(PUBLIC_FAILURES)>=30: status=429
                elif not correct: PUBLIC_FAILURES.append(now); status=401
                else: status=200
            else:
                for key in list(FAILURES):
                    FAILURES[key]=[x for x in FAILURES[key] if now-x<300]
                    if not FAILURES[key]: del FAILURES[key]
                if len(FAILURES.get(ip,[]))>=8: status=429
                elif not correct: FAILURES.setdefault(ip,[]).append(now); status=401
                else: FAILURES.pop(ip,None); status=200
        if status==429: self.fail('Espera unos minutos antes de volver a intentar.',429); return False
        if status==401: self.fail('Código de invitación incorrecto.',401); return False
        return True
    def post(self):
        if not self.same_origin(): return self.fail('Origen no permitido.',403)
        u=urlsplit(self.path); p=u.path
        if p=='/api/request-link':
            if AUTH_MODE!='link' or not AUTH: return self.fail('Registro por enlace no configurado.',503)
            body=json.loads(self.read_bytes(4096).decode())
            if not isinstance(body,dict): return self.fail('Solicitud inválida.')
            if not self.check_invite(str(body.get('code',''))[:100]): return
            channel=str(body.get('channel','')); recipient=str(body.get('contact',''))[:300]
            result=AUTH.request_link(channel,recipient)
            return self.json({'ok':True,**result})
        if p=='/api/verify':
            if AUTH_MODE!='link' or not AUTH: return self.fail('Registro no configurado.',503)
            body=json.loads(self.read_bytes(1024).decode())
            if not isinstance(body,dict): return self.fail('Solicitud inválida.')
            account=AUTH.verify(str(body.get('token',''))[:128])
            return self.json({'ok':True},200,[('Set-Cookie',cookie(token(account)))])
        if p=='/api/login':
            if AUTH_MODE!='code': return self.fail('Solicita un enlace personal para acceder.',403)
            ip=self.client_address[0]; now=time.monotonic()
            with RATE_LOCK:
                for key in list(FAILURES):
                    FAILURES[key]=[x for x in FAILURES[key] if now-x<300]
                    if not FAILURES[key]: del FAILURES[key]
                if len(FAILURES.get(ip,[]))>=8: return self.fail('Espera unos minutos antes de volver a intentar.',429)
            body=json.loads(self.read_bytes(1024).decode())
            code=str(body.get('code',''))[:100]
            if not hmac.compare_digest(code.encode(), ACCESS.encode()):
                with RATE_LOCK: FAILURES.setdefault(ip,[]).append(now)
                return self.fail('Código incorrecto.',401)
            with RATE_LOCK: FAILURES.pop(ip,None)
            return self.json({'ok':True},200,[('Set-Cookie',cookie(token()))])
        if p=='/api/logout': return self.json({'ok':True},200,[('Set-Cookie',cookie('',0))])
        if not self.authenticated(): return self.fail('Inicia sesión.',401)
        if p=='/api/upload': return self.upload(u)
        if p=='/api/search': return self.search()
        return self.fail('No encontrado.',404)
    def upload(self,u):
        if not UPLOAD_SLOTS.acquire(blocking=False): return self.fail('Hay muchas cargas activas; vuelve a intentar.',503)
        part=None; orig=None; preview=None
        try:
            n=self.length(MAX_FILE)
            if n==0: return self.fail('Archivo vacío.')
            with db() as c: used=c.execute('SELECT COALESCE(SUM(size),0) FROM photos').fetchone()[0]
            if used+n>MAX_TOTAL or shutil.disk_usage(DATA).free<n+MIN_FREE: return self.fail('Límite de almacenamiento alcanzado.',507)
            name=fsafe(parse_qs(u.query).get('name',['recuerdo'])[0]); pid=uuid.uuid4().hex
            part=FILES/(pid+'.part'); sha=hashlib.sha256(); remaining=n
            with part.open('xb') as f:
                while remaining:
                    b=self.rfile.read(min(remaining,1024*256))
                    if not b: raise ValueError('Transferencia incompleta.')
                    f.write(b); sha.update(b); remaining-=len(b)
            digest=sha.hexdigest()
            kind,ext,mime,im=classify(part)
            name=Path(name).stem+ext
            with LOCK:
                with db() as c:
                    existing=c.execute('SELECT id FROM photos WHERE digest=?',(digest,)).fetchone()
                    if existing: return self.json({'ok':True,'duplicate':True,'id':existing['id']})
                    used=c.execute('SELECT COALESCE(SUM(size),0) FROM photos').fetchone()[0]
                    if used+n>MAX_TOTAL: return self.fail('Límite de almacenamiento alcanzado.',507)
                    safe_stem=re.sub(r'[^\w .-]+','_',Path(name).stem,flags=re.UNICODE).strip(' .')[:100] or 'recuerdo'
                    stored=pid+'_'+safe_stem+ext; orig=FILES/stored
                    if im:
                        preview=PREVIEWS/(pid+'.jpg'); im.save(preview,format='JPEG',quality=85,optimize=True)
                    part.rename(orig)
                    c.execute('INSERT INTO photos(id,filename,stored,kind,mime,size,added,digest) VALUES(?,?,?,?,?,?,?,?)',(pid,name,stored,kind,mime,n,timestamp(),digest))
                orig=None; preview=None
            return self.json({'ok':True,'id':pid},201)
        finally:
            for f in (part,orig,preview):
                if f:
                    try: f.unlink(missing_ok=True)
                    except OSError: pass
            UPLOAD_SLOTS.release()
    def search(self):
        if not face_active() or FACE_STATUS!='ready' or ENGINE is None: return self.fail('Búsqueda facial no disponible.',503)
        if self.headers.get('X-Consent')!='yes': return self.fail('Debes aceptar la búsqueda voluntaria.',400)
        if not SEARCH_LOCK.acquire(blocking=False): return self.fail('Hay otra búsqueda activa. Intenta de nuevo.',503)
        try:
            data=self.read_bytes(MAX_SELFIE)
            try: _,im=image_open(io.BytesIO(data)); feats=ENGINE.features(im)
            except Exception: return self.fail('No se pudo analizar la selfie. Prueba con una foto clara.')
            if len(feats)!=1: return self.fail('La selfie debe mostrar exactamente un rostro claro.')
            with LOCK: current=list(FACE_CACHE.items())
            hits=[]
            for pid,features in current:
                score=max((float(np.dot(feats[0],f)) for f in features),default=-1)
                if score>=0.50: hits.append((score,pid))
            hits.sort(reverse=True)
            return self.json({'ids':[pid for _,pid in hits],'indexed':len(current),'note':'Coincidencias posibles; verifica las fotografías.'})
        finally: SEARCH_LOCK.release()


class Server(ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=32
    slots=threading.BoundedSemaphore(24)
    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False): self.shutdown_request(request); return
        try: super().process_request(request,client_address)
        except Exception: self.slots.release(); raise
    def process_request_thread(self,request,client_address):
        try: super().process_request_thread(request,client_address)
        finally: self.slots.release()

if __name__=='__main__':
    if len(ACCESS)<8 or len(SECRET)<32: raise SystemExit('Set GUEST_CODE >=8 and SESSION_SECRET >=32.')
    if PUBLIC_MODE and (AUTH_MODE!='link' or not SECURE_COOKIE or len(ACCESS)<16 or len(SECRET)<64):
        raise SystemExit('Public mode requires HTTPS, link auth, a 16+ character invite and 64+ character session secret.')
    init()
    if AUTH_MODE not in ('link','code'): raise SystemExit('Invalid AUTH_MODE')
    if AUTH_MODE=='link': AUTH=AuthLinks(db,SECRET,PUBLIC_URL,AUTH_CONFIG)
    if PUBLIC_MODE and (AUTH is None or AUTH.demo or AUTH.channels!=['email']):
        raise SystemExit('Public mode requires configured email-only delivery (no demo or SMS).')
    threading.Thread(target=index_worker,daemon=True).start()
    threading.Thread(target=drive_worker,daemon=True).start()
    print(f'NOELTHAR listening on {PORT}',flush=True)
    Server(('0.0.0.0',PORT),Handler).serve_forever()
