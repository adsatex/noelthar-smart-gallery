"""One-time invitation links; no raw recipient addresses or tokens stored in SQLite."""
from __future__ import annotations
import base64, hashlib, hmac, ipaddress, json, os, re, secrets, smtplib, ssl, sqlite3, time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

class LinkError(ValueError):
    def __init__(self,message,status=400): super().__init__(message); self.status=status

class AuthLinks:
    def __init__(self,db,secret,public_url,config_path):
        self.db=db; self.secret=secret; self.url=public_url.rstrip('/')
        path=Path(config_path); self.cfg=json.loads(path.read_text()) if path.is_file() else {}
        if not isinstance(self.cfg,dict): raise ValueError('Invalid delivery configuration')
        self.channels=[]
        for ch,keys in [('email',('host','port','mode','username','password','from')),('sms',('account_sid','auth_token','sender'))]:
            c=self.cfg.get(ch,{})
            if all(c.get(k) for k in keys): self.channels.append(ch)
        hostname=urlsplit(self.url).hostname or ''
        local=hostname=='localhost'
        try:
            addr=ipaddress.ip_address(hostname)
            local=addr.is_loopback or any(addr in ipaddress.ip_network(c) for c in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))
        except ValueError: pass
        self.demo=bool(self.cfg.get('demo',False)) and urlsplit(self.url).scheme=='http' and local
        if self.demo and not self.channels: self.channels=['email','sms']
        with self.db() as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS auth_links(
              digest TEXT PRIMARY KEY, account TEXT NOT NULL, expiration INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS auth_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, created INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS auth_accounts(account TEXT PRIMARY KEY, verified INTEGER NOT NULL);
              CREATE INDEX IF NOT EXISTS auth_req_time ON auth_requests(created);
              CREATE INDEX IF NOT EXISTS auth_req_account ON auth_requests(account,created);''')
    @staticmethod
    def normalize(channel,recipient):
        recipient=recipient.strip()
        if channel=='email':
            if len(recipient)>254 or not re.fullmatch(r'[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}',recipient):
                raise LinkError('Escribe un correo electrónico válido.')
            return recipient[:recipient.rindex('@')+1]+recipient[recipient.rindex('@')+1:].lower()
        if channel=='sms':
            s=re.sub(r'[\s()\-]','',recipient)
            if re.fullmatch(r'\d{10}',s): s='+1'+s
            if not re.fullmatch(r'\+[1-9]\d{7,14}',s): raise LinkError('Escribe el número con código de país, por ejemplo +1 555 123 4567.')
            return s
        raise LinkError('Método de acceso inválido.')
    def account(self,channel,recipient):
        return hmac.new(self.secret,('contact:'+channel+':'+recipient.lower()).encode(),hashlib.sha256).hexdigest()
    def digest(self,token): return hmac.new(self.secret,('link:'+token).encode(),hashlib.sha256).hexdigest()
    def request_link(self,channel,recipient):
        if channel not in self.channels: raise LinkError('Este método de envío aún no está configurado.',503)
        recipient=self.normalize(channel,recipient); account=self.account(channel,recipient); now=int(time.time())
        raw=secrets.token_urlsafe(32); digest=self.digest(raw)
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM auth_requests WHERE created<?',(now-86400,))
            c.execute('DELETE FROM auth_links WHERE expiration<?',(now,))
            if c.execute('SELECT COUNT(*) FROM auth_requests WHERE created>?',(now-3600,)).fetchone()[0]>=40: raise LinkError('Se alcanzó el límite temporal de invitaciones. Intenta más tarde.',429)
            if c.execute('SELECT COUNT(*) FROM auth_requests WHERE account=? AND created>?',(account,now-600)).fetchone()[0]>=2: raise LinkError('Ya solicitaste un enlace recientemente. Revisa tus mensajes o espera unos minutos.',429)
            if c.execute('SELECT COUNT(*) FROM auth_requests WHERE account=?',(account,)).fetchone()[0]>=8: raise LinkError('Se alcanzó el límite de enlaces para este contacto.',429)
            c.execute('UPDATE auth_links SET used=1 WHERE account=?',(account,))
            c.execute('INSERT INTO auth_requests(account,created) VALUES(?,?)',(account,now))
            c.execute('INSERT INTO auth_links(digest,account,expiration) VALUES(?,?,?)',(digest,account,now+1800))
        link=self.url+'/#verify='+raw
        try:
            if channel not in ('email','sms'): raise LinkError('Método no válido.')
            if self.demo and not self.cfg.get(channel): return {'sent':False,'demo_link':link}
            if channel=='email': self.send_email(recipient,link)
            else: self.send_sms(recipient,link)
        except Exception:
            with self.db() as c: c.execute('UPDATE auth_links SET used=1 WHERE digest=?',(digest,))
            raise LinkError('No se pudo enviar el enlace. Confirma el contacto o avisa al anfitrión.',502) from None
        return {'sent':True}
    def send_email(self,recipient,link):
        p=self.cfg['email']; m=EmailMessage(); m['From']=p['from']; m['To']=recipient; m['Subject']='Tu acceso a NOËLTHAR'
        m.set_content('Tu enlace personal para entrar a la galería de Nochebuena:\n\n'+link+'\n\nCaduca en 30 minutos y funciona una sola vez. No lo compartas. Si no lo solicitaste, ignora este mensaje.')
        context=ssl.create_default_context(); port=int(p['port'])
        if p['mode']=='ssl':
            with smtplib.SMTP_SSL(p['host'],port,timeout=20,context=context) as client:
                client.login(p['username'],p['password']); client.send_message(m)
        elif p['mode']=='starttls':
            with smtplib.SMTP(p['host'],port,timeout=20) as client:
                client.ehlo(); client.starttls(context=context); client.ehlo(); client.login(p['username'],p['password']); client.send_message(m)
        else: raise RuntimeError('SMTP TLS required')
    def send_sms(self,recipient,link):
        p=self.cfg['sms']; sid=p['account_sid']; sender=p['sender']
        if not re.fullmatch(r'AC[0-9a-fA-F]{32}',sid): raise RuntimeError('Invalid provider SID')
        auth=base64.b64encode((sid+':'+p['auth_token']).encode()).decode()
        data={'To':recipient,'Body':'NOELTHAR: Tu enlace de acceso (30 min, un uso): '+link}
        if sender.startswith('MG'): data['MessagingServiceSid']=sender
        else: data['From']=sender
        req=Request(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',data=urlencode(data).encode(),headers={'Authorization':'Basic '+auth,'Content-Type':'application/x-www-form-urlencoded'},method='POST')
        with urlopen(req,timeout=20,context=ssl.create_default_context()) as r:
            if r.status not in (200,201): raise RuntimeError('Message not accepted')
            # Provider acceptance is not proof of delivery.
            result=json.load(r)
            if result.get('status') in ('failed','undelivered','canceled'): raise RuntimeError('Message rejected')
    def verify(self,raw):
        if not re.fullmatch(r'[A-Za-z0-9_-]{40,64}',raw): raise LinkError('Enlace inválido o vencido.',401)
        now=int(time.time()); digest=self.digest(raw)
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT account FROM auth_links WHERE digest=? AND used=0 AND expiration>?',(digest,now)).fetchone()
            if not row: raise LinkError('Enlace inválido, vencido o ya utilizado. Solicita otro.',401)
            account=row[0]; c.execute('UPDATE auth_links SET used=1 WHERE digest=?',(digest,))
            c.execute('INSERT OR REPLACE INTO auth_accounts(account,verified) VALUES(?,?)',(account,now))
        return account
