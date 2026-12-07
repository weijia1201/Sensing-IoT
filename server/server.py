import json, sqlite3, secrets, threading, time, math, io, zipfile, os, sys, ipaddress
from pathlib import Path
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from xml.sax.saxutils import escape
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from calibration import apply_calibration, init_calibration, load_calibration, soil_percent
from care import read_report, recommendation
from pump_control import PumpStore, PumpError

DATA = ROOT / 'data'
DATA.mkdir(exist_ok=True)
CONFIG = ROOT / 'config.json'
if not CONFIG.exists():
    CONFIG.write_text(json.dumps({'api_token': secrets.token_urlsafe(32), 'host': '0.0.0.0', 'port': 5000}, indent=2), encoding='utf-8')
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
DB = DATA / 'sensors.sqlite3'
PUMP = PumpStore(DATA / 'pump_control.sqlite3')
PUMP_TOKEN = secrets.token_urlsafe(32)
FIELDS = ['device_id','uptime_ms','adc_bits','light_raw','soil_raw','soil_relative_percent','temperature_c','air_temperature_c']
SYNC = {'last_success':None,'error':None}
@contextmanager
def connect():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
with connect() as c:
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('CREATE TABLE IF NOT EXISTS readings (id INTEGER PRIMARY KEY, received_at TEXT NOT NULL, device_id TEXT NOT NULL, uptime_ms INTEGER, adc_bits INTEGER, light_raw INTEGER, soil_raw INTEGER, soil_relative_percent REAL, temperature_c REAL, air_temperature_c REAL)')
    if any(column['name'] == 'air_humidity_rh' for column in c.execute('PRAGMA table_info(readings)')):
        c.execute('ALTER TABLE readings DROP COLUMN air_humidity_rh')
    c.execute('CREATE INDEX IF NOT EXISTS device_time ON readings(device_id,received_at)')
    c.execute('CREATE TABLE IF NOT EXISTS care_reports (reading_id INTEGER PRIMARY KEY REFERENCES readings(id), payload TEXT NOT NULL)')
    init_calibration(c)

def excel_bytes():
    # Standard OOXML; inline strings prevent formula injection from device IDs.
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Readings UTC" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        with z.open('xl/worksheets/sheet1.xml','w') as sheet, connect() as c:
            sheet.write(b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" state="frozen"/></sheetView></sheetViews><sheetData>')
            profiles = load_calibration(c)
            rows=c.execute('SELECT * FROM readings ORDER BY id')
            def row(values):
                cells=[]
                for v in values:
                    if v is None: cells.append('<c/>')
                    elif isinstance(v,(int,float)): cells.append(f'<c><v>{v}</v></c>')
                    else: cells.append('<c t="inlineStr"><is><t>'+escape(str(v))+'</t></is></c>')
                sheet.write(('<row>'+''.join(cells)+'</row>').encode())
            row(['id','received_at_utc']+FIELDS+['light_lux_estimate'])
            columns = ['id', 'received_at'] + FIELDS + ['light_lux_estimate']
            for record in rows:
                reading = apply_calibration(record, profiles)
                row([reading[field] for field in columns])
            sheet.write(b'</sheetData></worksheet>')
    return b.getvalue()

def sync():
    while True:
        try:
            temp=DATA/'readings.tmp'
            temp.write_bytes(excel_bytes())
            os.replace(temp,DATA/'readings.xlsx')
            SYNC.update(last_success=datetime.now(timezone.utc).isoformat(),error=None)
        except Exception as e: SYNC['error']=str(e)
        time.sleep(15)

def validate(d):
    if not isinstance(d,dict): raise ValueError('JSON object required')
    if not isinstance(d.get('device_id'),str) or not 1<=len(d['device_id'])<=64 or not all(32<=ord(x)<=126 for x in d['device_id']): raise ValueError('invalid device_id')
    for k in FIELDS[1:]:
        v=d.get(k)
        if v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)): raise ValueError('invalid '+k)
    for k in ['uptime_ms','adc_bits','light_raw','soil_raw']:
        if d.get(k) is not None and int(d[k])!=d[k]: raise ValueError(k+' must be integer')
    bits=d.get('adc_bits',12)
    if bits not in [10,12,14,16]: raise ValueError('invalid adc_bits')
    for k in ['light_raw','soil_raw']:
        if d.get(k) is not None and not 0<=d[k]<2**bits: raise ValueError('invalid '+k)
    for k,lo,hi in [('temperature_c',-55,125),('air_temperature_c',-40,80),('uptime_ms',0,4294967295)]:
        if d.get(k) is not None and not lo<=d[k]<=hi: raise ValueError('invalid '+k)

def save_reading(data):
    validate(data)
    care = read_report(data)
    data = dict(data)
    data['soil_relative_percent'] = soil_percent(data.get('soil_raw'))
    values = [datetime.now(timezone.utc).isoformat()] + [data.get(field) for field in FIELDS]
    with connect() as connection:
        cursor = connection.execute(
            'INSERT INTO readings (received_at,' + ','.join(FIELDS) + ') VALUES (' + ','.join('?' for _ in values) + ')',
            values,
        )
        if care is not None:
            connection.execute('INSERT INTO care_reports VALUES (?, ?)', (cursor.lastrowid, json.dumps(care)))
        return cursor.lastrowid


def latest_care(device):
    with connect() as connection:
        if device:
            reading = connection.execute('SELECT * FROM readings WHERE device_id=? ORDER BY id DESC LIMIT 1', (device,)).fetchone()
        else:
            reading = connection.execute('SELECT * FROM readings ORDER BY id DESC LIMIT 1').fetchone()
        if reading is None:
            return None
        stored = connection.execute('SELECT payload FROM care_reports WHERE reading_id=?', (reading['id'],)).fetchone()
        calibrated = apply_calibration(reading, load_calibration(connection))
        return recommendation(calibrated, stored[0] if stored else None)

class Handler(BaseHTTPRequestHandler):
    def lan_telemetry_only(self):
        return (getattr(self.server, 'lan_telemetry_only', False)
                and not ipaddress.ip_address(self.client_address[0]).is_loopback)

    def send(self,status,obj,ctype='application/json; charset=utf-8'):
        body = json.dumps(obj,ensure_ascii=False,allow_nan=False).encode() if ctype.startswith('application/json') else obj
        self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('X-Frame-Options','DENY'); self.end_headers(); self.wfile.write(body)

    def read_json(self):
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= 8192:
            raise ValueError('invalid body size')
        self.connection.settimeout(5)
        return json.loads(self.rfile.read(size))

    def pump_access(self, write=False):
        host = self.headers.get('Host', '')
        try:
            parsed = urlparse('http://' + host)
            local = ipaddress.ip_address(self.client_address[0]).is_loopback
            valid_host = parsed.hostname in ('localhost', '127.0.0.1', '::1') and parsed.port == self.server.server_port
        except ValueError:
            local = valid_host = False
        if not local or not valid_host:
            self.send(403, {'error':'Pump control is available only on the server computer.'})
            return False
        if write:
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + host:
                self.send(403, {'error':'Cross-site pump control is disabled.'})
                return False
            if not secrets.compare_digest(self.headers.get('X-Pump-Token',''), PUMP_TOKEN):
                self.send(403, {'error':'The control session expired. Refresh the page.'})
                return False
        return True

    def do_GET(self):
        if self.lan_telemetry_only():
            return self.send(403, {'error':'Open the dashboard on the server computer. This network endpoint accepts sensor uploads.'})
        u=urlparse(self.path); q=parse_qs(u.query)
        if u.path == '/pump':
            self.send_response(302)
            self.send_header('Location', '/')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return
        if u.path == '/api/pump/status':
            if not self.pump_access(): return
            status = PUMP.snapshot(); status['control_token'] = PUMP_TOKEN; status['preview'] = CFG.get('preview', False)
            return self.send(200,status)
        if u.path=='/': return self.send(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
        if u.path=='/api/care':
            return self.send(200, {'care': latest_care(q.get('device', [''])[0])})
        if u.path=='/api/status':
            with connect() as c: total=c.execute('SELECT COUNT(*) FROM readings').fetchone()[0]
            try:
                collection=json.loads((ROOT/'autostart-status.json').read_text(encoding='utf-8-sig'))
                if not isinstance(collection,dict): collection={}
            except (OSError,ValueError): collection={}
            return self.send(200,{'total':total,'excel':SYNC,'watering':'MANUAL_USB','pump_control':True,'database':str(DB),'collection':collection})
        if u.path=='/api/readings':
            try:
                limit=max(1,min(1000,int(q.get('limit',['300'])[0])))
                before=int(q.get('before',['9223372036854775807'])[0])
            except ValueError: return self.send(400,{'error':'invalid limit/before'})
            where=['id < ?']; args=[before]
            for field,param in [('device_id','device'),('received_at','from'),('received_at','to')]:
                if q.get(param):
                    where.append(field+(' = ?' if param=='device' else ' >= ?' if param=='from' else ' <= ?')); args.append(q[param][0])
            with connect() as c:
                profiles = load_calibration(c)
                rows=[apply_calibration(r, profiles) for r in c.execute('SELECT * FROM readings WHERE '+' AND '.join(where)+' ORDER BY id DESC LIMIT ?',args+[limit])]
                devices=[r[0] for r in c.execute('SELECT DISTINCT device_id FROM readings ORDER BY device_id')]
            points = profiles.get((rows[0]['device_id'], rows[0]['adc_bits']), {}) if rows else {}
            calibration = {
                'light_reference_adc': points.get('light', {}).get('adc'),
                'light_reference_lux': points.get('light', {}).get('reference_lux'),
            }
            return self.send(200,{'rows':rows,'devices':devices,'calibration':calibration})
        if u.path=='/api/export.xlsx':
            return self.send(200,excel_bytes(),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.send(404,{'error':'not found'})
    def do_POST(self):
        if self.lan_telemetry_only() and self.path != '/api/v1/readings':
            return self.send(403, {'error':'This network endpoint accepts sensor uploads only.'})
        if self.path in ('/api/pump/run', '/api/pump/stop'):
            if not self.pump_access(write=True): return
            try:
                data = self.read_json()
                if not isinstance(data, dict): raise ValueError('JSON object required')
                action = 'RUN' if self.path.endswith('/run') else 'STOP'
                command = PUMP.submit(action, data.get('request_id'), data.get('duration_ms'))
                return self.send(202, {'command':command})
            except PumpError as error:
                return self.send(error.status, {'error':str(error)})
            except (ValueError, TypeError, TimeoutError) as error:
                return self.send(400, {'error':str(error)})
        if self.path=='/api/v1/watering': return self.send(501,{'state':'RESERVED','message':'This watering endpoint is reserved.'})
        if self.path!='/api/v1/readings': return self.send(404,{'error':'not found'})
        if not secrets.compare_digest(self.headers.get('X-API-Key',''),CFG['api_token']): return self.send(401,{'error':'invalid API key'})
        try:
            rid=save_reading(self.read_json())
            self.send(201,{'id':rid,'saved':True})
        except (ValueError,TypeError,TimeoutError) as e: self.send(400,{'error':str(e)})

if __name__=='__main__':
    wifi_mode = '--wifi' in sys.argv
    threading.Thread(target=sync,daemon=True).start()
    print(f"Dashboard: http://localhost:{CFG['port']}",flush=True)
    with ThreadingHTTPServer(('0.0.0.0' if wifi_mode else CFG['host'], CFG['port']), Handler) as http:
        http.lan_telemetry_only = wifi_mode
        http.serve_forever()
