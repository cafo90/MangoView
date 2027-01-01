# -*- coding: utf-8 -*-
"""앱을 실제로 켜서 조작하며 상태를 적는다 (run.py가 부른다).
drive.py 소스폴더 부분(A~D) 결과폴더 작업폴더 _libs폴더"""
import sys,os,json,shutil,threading,time,traceback,collections
S=os.path.dirname(os.path.abspath(__file__)); D=os.path.abspath(sys.argv[1]); part=sys.argv[2]
W=os.path.abspath(sys.argv[3]); K=os.path.abspath(sys.argv[4])      # K: data와 model이 있는 곳
shutil.rmtree(W,ignore_errors=True); os.makedirs(W+'/la/MangoView')
os.environ.update(LOCALAPPDATA=W+'\\la',IV_DBG='1',IV_ASSOC='Software\\MangoViewTest\\%d'%os.getpid()); out=open(W+'/out.txt','w',encoding='utf-8'); sys.stdout=sys.stderr=out
sys.path[:0]=[D,sys.argv[5]]
CF=W+'/la/MangoView/'
json.dump({'muted':True,'geom':'1200x800+20+20'},open(CF+'viewer_state.json','w'))
shutil.copytree(K+'/data',W+'/data')
# 가짜 번역 서버
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(s,*a): pass
    def rep(s,o):
        b=json.dumps(o).encode(); s.send_response(200); s.send_header('Content-Length',str(len(b))); s.end_headers(); s.wfile.write(b)
    def do_GET(s): s.rep({'loaded':True,'model':'m','data':[{'id':'m'}]})
    def do_POST(s):
        q=json.loads(s.rfile.read(int(s.headers['Content-Length'])))
        ids=q['response_format']['json_schema']['schema']['required']
        s.rep({'choices':[{'finish_reason':'stop','message':{'content':json.dumps({i:'번역된 문장입니다' for i in ids})}}]})
srv=ThreadingHTTPServer(('127.0.0.1',0),H); threading.Thread(target=srv.serve_forever,daemon=True).start()
json.dump({'addr':'127.0.0.1:%d'%srv.server_port},open(CF+'trans.json','w'))
if part=='B':
    os.environ['CUDA_VISIBLE_DEVICES']='-1'      # 음성 인식은 CPU로: 결과가 늘 같고 GPU를 다투지 않는다
    json.dump({'model':'small'},open(CF+'tune.json','w')); shutil.copytree(K+'/model',CF+'whisper/small')
    for n in('speechlib','whisper'): shutil.copytree(K+'/tiny/MangoView/'+n,CF+n,dirs_exist_ok=True)
# 실행된 함수 모으기
seen=set(); M=sys.monitoring; M.use_tool_id(3,'cov')
def started(c,off):
    if D.lower() in c.co_filename.lower(): seen.add(c.co_name+('' if c.co_name!='<lambda>' else ''))
    return M.DISABLE
M.register_callback(3,M.events.PY_START,started); M.set_events(3,M.events.PY_START)
import tkinter as tk
from tkinter import messagebox,filedialog
R=collections.OrderedDict(); errs=[]; asked=[]
def note(k,v): R[k]=v; out.write('%s = %s\n'%(k,json.dumps(v,ensure_ascii=False,default=str)[:300])); out.flush()
def err(*a): errs.append(''.join(traceback.format_exception(*a[:3]))); out.write('!!ERR '+errs[-1]+'\n'); out.flush()
tk.Tk.report_callback_exception=lambda s,*a: err(*a)
threading.excepthook=lambda a: err(a.exc_type,a.exc_value,a.exc_traceback)
ans={'dir':'','open':'','save':''}
for n in('askyesno','askyesnocancel','showinfo','showwarning','showerror','askokcancel'):
    setattr(messagebox,n,lambda t='',m='',*a,_n=n,**k:(asked.append((_n,t,str(m)[:60].replace(W,''))),True)[1])
filedialog.askdirectory=lambda **k: ans['dir']; filedialog.askopenfilename=lambda **k: ans['open']; filedialog.asksaveasfilename=lambda **k: ans['save']
def menu(m,run=()):
    r=[]
    for i in range((m.index('end') if m.index('end') is not None else -1)+1):
        t=m.type(i)
        if t in('separator','tearoff'): continue
        e=[m.entrycget(i,'label'),t,str(m.entrycget(i,'state'))]
        if t=='cascade':
            s=m.nametowidget(m.entrycget(i,'menu'))
            if s.cget('postcommand'): s.tk.call(s.cget('postcommand'))
            e.append(menu(s))
        r.append(e)
    return r
popped=[]
tk.Menu.tk_popup=lambda s,*a: popped.append(menu(s)); tk.Menu.post=lambda s,*a: popped.append(menu(s))
import mangoview as V
def G(n):
    if hasattr(V,n): return getattr(V,n)
    for k,m in list(sys.modules.items()):
        if k.startswith('mango.') and hasattr(m,n): return getattr(m,n)
    raise NameError(n)
G('dbg').__globals__['DBG']=W+'/debug.log'      # 앱이 삼킨 오류(FAIL)도 비교한다
os.startfile=lambda *a:None
import subprocess
A=V.App; box={}
class App2(A):
    def __init__(s,*a): super().__init__(*a); box['a']=s
V.App=App2
def key(a,k,**kw): a.root.event_generate(k,**kw)
class Ev: x_root=y_root=100; x=y=60; state=0; widget=None; delta=120; num=1
def wait(f,t=20,why=''):
    e=time.time()+t
    while not f():
        if time.time()>e: note('시간 초과 '+why,traceback.format_stack()[-3][-90:]); return
        yield 40
def opened(a,p,**k):
    n=[0]                       # 잠깐 비는 틈에 속지 않게 0.8초 이어져야 끝난 것으로 본다
    def f():
        n[0]=n[0]+1 if not a._loading and not a._scanning and not a._warming and len(a.records)==f.k else 0
        f.k=len(a.records); return n[0]>=20
    f.k=-1; yield from wait(f,25,'열기'); yield 100
def st(a): return [len(a.records),len(a.view_recs),[r.name for r in a.grid.recs][:60],len(a.grid.ztiles),a._title() if hasattr(a,'_title') else a.root.title()]
def try_(k,f):
    try: r=f(); return r
    except Exception: err(*sys.exc_info()); note('실패 '+k,1)
exec(open(S+'/steps_%s.py'%part,encoding='utf-8').read())
def drive():
    a=box['a']; it=steps(a)
    def go():
        try: d=next(it)
        except StopIteration: note('끝',1); a._on_close(); return
        except Exception: err(*sys.exc_info()); a.root.destroy(); return
        a.root.after(d,go)
    a.root.after(300,go); tick(a)
_ml=tk.Tk.mainloop
def ml(s,n=0): drive(); _ml(s,n)
tk.Tk.mainloop=tk.Misc.mainloop=ml
import faulthandler
def beat():      # 창이 3초 넘게 대답하지 않으면 그때의 스택을 남긴다. 이 스레드도 못 돌았으면 PC 쪽
    p=time.time()
    while 1:
        time.sleep(.25); n=time.time()
        if n-p>2: out.write('@@감시 스레드도 %.1f초 멈춤 %s\n'%(n-p,time.strftime('%X'))); out.flush()
        p=n
        if hb[0] and n-hb[0]>3: 
            out.write('@@창 멈춤 %s\n'%time.strftime('%X')); out.flush(); faulthandler.dump_traceback(out); out.flush(); hb[0]=0
hb=[0]; threading.Thread(target=beat,daemon=True).start()
def tick(a):
    hb[0]=time.time(); a.root.after(200,tick,a)
sys.argv=['mangoview.py',W+('\\data\\lib' if part!='C' else '\\data\\묶음.zip')]
try: V.main()
except BaseException: err(*sys.exc_info())
time.sleep(.5)
json.dump({'R':R,'asked':asked,'errs':errs,'popped':popped,'seen':sorted(seen)},open(W+'/res.json','w',encoding='utf-8'),ensure_ascii=False,indent=1,default=str)
print('완료 errs',len(errs),'함수',len(seen)); out.flush(); os._exit(0)
