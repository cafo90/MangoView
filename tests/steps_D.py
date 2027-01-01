# 마우스, 자막 형식(SMI/ASS), 비디오카드 재생, COM 끌어 놓기, 원격(WebDAV)
import urllib.parse as U, email.utils
class Dav(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(s,*a): pass
    def p(s): return W+'/data/lib'+U.unquote(U.urlsplit(s.path).path).rstrip('/')
    def do_PROPFIND(s):
        s.rfile.read(int(s.headers.get('Content-Length',0))); p=s.p()
        if not os.path.exists(p): return s.send_error(404)
        base=U.unquote(s.path).rstrip('/'); it=[(base+'/',p)]+([(base+'/'+n,p+'/'+n) for n in sorted(os.listdir(p))] if s.headers.get('Depth')=='1' and os.path.isdir(p) else [])
        x='<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">'+''.join('<D:response><D:href>%s</D:href><D:propstat><D:prop><D:resourcetype>%s</D:resourcetype><D:getcontentlength>%d</D:getcontentlength><D:getlastmodified>%s</D:getlastmodified></D:prop></D:propstat></D:response>'%(U.quote(h),'<D:collection/>' if os.path.isdir(f) else '',os.path.getsize(f),email.utils.formatdate(os.path.getmtime(f),usegmt=True)) for h,f in it)+'</D:multistatus>'
        b=x.encode(); s.send_response(207); s.send_header('Content-Length',str(len(b))); s.end_headers(); s.wfile.write(b)
    def do_GET(s):
        d=open(s.p(),'rb').read(); a,b=0,len(d); r=s.headers.get('Range'); 
        if r: q=r.split('=')[1].split('-'); a=int(q[0]); b=min(len(d),int(q[1])+1) if q[1] else b; s.send_response(206); s.send_header('Content-Range','bytes %d-%d/%d'%(a,b-1,len(d)))
        else: s.send_response(200)
        s.send_header('Content-Length',str(b-a)); s.end_headers(); s.wfile.write(d[a:b])
def steps(a):
    g=a.grid; yield from opened(a,0); cv=g.canvas; T=[1000]
    def m(w,ev,x,y,**k): T[0]+=900; try_(ev,lambda:w.event_generate(ev,x=x,y=y,time=T[0],**k))
    for x,y in((150,400),(400,400),(400,500)): m(cv,'<Motion>',x,y); yield 250; m(cv,'<Button-1>',x,y); m(cv,'<ButtonRelease-1>',x,y); yield 80
    note('클릭 선택',[g.sel,sorted(g.sel_set)]); m(cv,'<Button-1>',150,400,state=4); m(cv,'<ButtonRelease-1>',150,400,state=4); yield 80; note('Ctrl 클릭',len(g.sel_set))
    m(cv,'<Motion>',150,400); yield 1100; m(cv,'<MouseWheel>',150,400,delta=-120); yield 300; note('휠',round(g.view_pos()[2] if isinstance(g.view_pos(),tuple) and len(g.view_pos())>2 else 0)); m(cv,'<MouseWheel>',150,400,delta=120); yield 200
    m(cv,'<Button-3>',150,400); yield 100; vi=[i for i,r in enumerate(g.recs) if r.fname=='영상.mp4'][0]; g.sel=vi; g.reveal_sel(); g._set_hover(vi); yield 100; g._hover_play(vi); yield 1500; g._set_hot(vi); yield 100; g.hover_stop(1.0); yield 100
    a.open_preview([i for i,r in enumerate(g.recs) if r.fname=='사진 05.jpg'][0]); yield 800; pc=a.preview['canvas'] if 'canvas' in a.preview else a.preview.get('cv')
    a._pv_toggle_100(); yield 200
    for ev,x,y in(('<Motion>',300,300),('<Button-1>',300,300),('<B1-Motion>',340,360),('<ButtonRelease-1>',340,360),('<MouseWheel>',300,300)): m(pc,ev,x,y,**({'delta':120,'state':4} if 'Wheel' in ev else {})); yield 100
    m(pc,'<Button-3>',300,300); yield 100; a._pv_copy(Ev()) if 1 else 0; yield 100; a._pv_scroll(60) if a._pv_scroll.__code__.co_argcount==2 else None; a._pv_escape(); yield 200
    if a.preview is not None: a.close_preview(); yield 200
    a.open_preview([i for i,r in enumerate(g.recs) if r.fname=='영상.mp4'][0]); yield 1300
    for x in('ass','smi','vtt'): pass
    open(W+'/x.smi','w',encoding='cp949').write('<SAMI><BODY><SYNC Start=1000><P Class=KRCC>첫 줄<SYNC Start=3000><P Class=KRCC>&nbsp;<SYNC Start=5000><P Class=KRCC>둘째 줄</BODY></SAMI>')
    open(W+'/x.ass','w',encoding='utf-8').write('[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,D,,0,0,0,,{\\b1}하나\nDialogue: 0,0:00:04.00,0:00:06.00,D,,0,0,0,,둘\n')
    for x in('smi','ass'): ans['open']=W+'\\x.'+x; try_('sub_open',a._sub_open); yield 500; note('자막 '+x,[str(c) for c in a._sub_track().cues()] if a._sub_track() else None)
    a._cue_toggle(); yield 500; pc=a.preview['canvas'] if 'canvas' in a.preview else a.preview.get('cv'); w=pc.winfo_width()
    for ev in('<Motion>','<Button-1>','<ButtonRelease-1>'): m(pc,ev,w-90,160); yield 200
    a._cue_toggle(); a._v_volume(40) if a._v_volume.__code__.co_argcount==2 else None; a._sub_move_reset(); yield 100
    gv=[v for k,v in vars(a).items() if 'gpu' in k and hasattr(v,'set')]; note('gpu 변수',len(gv)); 
    for v in gv: v.set(True)
    try_('gpu',a._gpu_apply); yield 1500; note('비디오카드 재생',[a._player is not None,a._player.position()>.2]); a.close_preview(); yield 300
    try_('get_cublas',lambda:G('find_cublas')())
    # 실제 COM 끌어 놓기: 복사, 이동, 열기
    os.makedirs(W+'/in'); 
    for n in('복사할.jpg','옮길.jpg'): shutil.copy(W+'/data/lib/사진 01.jpg',W+'/in/'+n)
    for k,n in((8,'복사할.jpg'),(4,'옮길.jpg')): os.environ['IV_DNDTEST']='%d*%s'%(k,W+'\\in\\'+n); G('_dnd_selftest')(a.root,a); yield 1800
    note('끌어 놓기',[sorted(os.listdir(W+'/in')),[os.path.exists(W+'/data/lib/'+n) for n in('복사할.jpg','옮길.jpg')]])
    os.environ['IV_DNDTEST']='0*'+W+'\\data\\눌린.zip'; G('_dnd_selftest')(a.root,a); yield 1200; yield from opened(a,0); note('끌어 열기',a.root.title())
    # 원격
    v=ThreadingHTTPServer(('127.0.0.1',0),Dav); threading.Thread(target=v.serve_forever,daemon=True).start(); u='webdav://127.0.0.1:%d'%v.server_port
    a.open_zip(u+'/'); yield 900; yield from opened(a,0); yield 500; note('원격',[len(a.records),sorted(r.name for r in a.records)[:50],sum(r.width>0 for r in a.records)])
    a.open_preview([i for i,r in enumerate(g.recs) if r.fname=='영상.mp4'][0]); yield 3000; note('원격 재생',[a._player is not None and a._player.position()>.2,a._sub_track() is not None]); a.close_preview(); yield 300
    a.open_zip(u+'/묶음.zip'); yield 900; yield from opened(a,0); note('원격 zip',st(a)[:3]); a.open_zip(u+'/없음'); yield 1500; note('원격 없음',a.status_var.get().replace(str(v.server_port),''))
    a.show_recent_picker(''); yield 300
