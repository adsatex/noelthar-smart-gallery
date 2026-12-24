"""Permission-restricted transactional delivery configuration; secrets enter only in terminal."""
import getpass,json,os,re,sys
from pathlib import Path

p=Path('secrets/delivery.json'); p.parent.mkdir(mode=0o700,exist_ok=True); p.parent.chmod(0o700)
if p.exists():
    if input('Ya existe configuracion de envio. ¿Cambiarla? [s/N]: ').strip().lower() not in ('s','y'): sys.exit(0)
print('\nRegistro por enlace personal:')
print('  1. Correo electrónico (SMTP con TLS)\n  2. SMS (Twilio)\n  3. Correo y SMS\n  4. Modo de prueba local sin envío real\n  5. Aún no conectar proveedores')
choice=input('Elige una opción [4]: ').strip() or '4'
if choice not in ('1','2','3','4','5'): sys.exit('Opción incorrecta. Repite el instalador.')
cfg={}
if choice in ('1','3'):
    print('Usa un remitente autorizado por tu proveedor SMTP. No uses tu contraseña normal de Google.')
    h=input('Servidor SMTP [smtp.gmail.com]: ').strip() or 'smtp.gmail.com'
    port=input('Puerto SMTP [587]: ').strip() or '587'
    if port not in ('465','587'): sys.exit('Por seguridad elige 465 (TLS) o 587 (STARTTLS).')
    usr=input('Usuario SMTP (normalmente correo completo): ').strip(); sender=input(f'Remitente [{usr}]: ').strip() or usr
    pwd=getpass.getpass('Contraseña de aplicación/SMTP (no se mostrará): ')
    if not usr or not sender or not pwd: sys.exit('Faltan datos SMTP.')
    # Google app passwords may be displayed in groups separated by spaces.
    if h=='smtp.gmail.com': pwd=pwd.replace(' ','')
    cfg['email']={'host':h,'port':int(port),'mode':'ssl' if port=='465' else 'starttls','username':usr,'password':pwd,'from':sender}
if choice in ('2','3'):
    print('SMS requiere una cuenta Twilio con remitente autorizado. Pueden existir cargos por envío; no se comprará nada desde este script.')
    sid=input('Twilio Account SID: ').strip(); token=getpass.getpass('Twilio Auth Token (no se mostrará): '); sender=input('Numero Twilio +1... o Messaging Service SID MG...: ').strip()
    if not re.fullmatch(r'AC[0-9a-fA-F]{32}',sid) or not token or not (re.fullmatch(r'\+[1-9]\d{7,14}',sender) or re.fullmatch(r'MG[0-9a-fA-F]{32}',sender)): sys.exit('Datos Twilio inválidos.')
    cfg['sms']={'account_sid':sid,'auth_token':token,'sender':sender}
if choice=='4': cfg['demo']=True
# Atomic private write; never log credentials.
tmp=p.with_suffix('.tmp'); fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
with os.fdopen(fd,'w') as f: json.dump(cfg,f,indent=2)
os.replace(tmp,p); p.chmod(0o600)
print('Configuración guardada. Los secretos no se incluirán en la imagen Docker ni se copiarán a Drive.')
