# 사진과 목록: 정렬, 필터, 검색, 크게 보기, 슬라이드쇼, 중복 찾기, 내보내기, 폴더 감시
def steps(a):
    g=a.grid; yield from opened(a,0); note('열기',st(a))
    for d in a.records[:3]: note('팁 '+d.name,try_('tip',lambda:str(a.rec_tip(d)).replace(W,'')))
    note('exif',sorted((r.name,r.width,r.height,r.date_ts,str(sorted(r.exif))) for r in a.records))
    for v in G('SORT_LABELS'):
        a.sort_var.set(v); a.apply_sort(); yield 60; note('정렬 '+v,[r.name for r in g.recs])
    a._flt_toggle(); yield 200
    for nm in dir(a):
        if nm.startswith('_flt') and nm.endswith('var'): note(nm,1)
    a._flt_vars['px'].set('1080p 이상'); a._flt_vars['kind'].set('사진만'); a._flt_vars['d0'].set('2024-03'); a._flt_apply(); yield 150; note('필터',[r.name for r in g.recs]); a._flt_reset(); yield 100
    (a.search_var.set('03'),a._search_debounce()); yield 700; note('검색',[r.name for r in g.recs]); 
    (a.search_var.set(''),a._search_debounce())
    yield 700
    ph=[i for i,r in enumerate(g.recs) if r.ext=='.jpg']
    g.select_all(); a.update_sel_label(); yield 100; note('선택',len(g.sel_set)); g.clear_sel()
    for dx,dy in((1,0),(0,1),(1,1),(-1,0)): g.move_sel(dx,dy); yield 40
    note('sel',g.sel); e=Ev(); e.widget=g
    a.show_menu(e,[g.recs[ph[0]]]); a.show_menu(e,[g.recs[i] for i in ph[:3]]); yield 100
    if hasattr(a,'show_blank_menu'):
        a.show_blank_menu(e); a._open_menu(); note('빈 곳과 열기 메뉴',popped[-2:])
    a._dens_step(1); yield 200; a._dens_step(-1); yield 200
    a.copy_info(g.recs[ph[0]]); g.sel_set.update(ph[:2]); a.copy_paths(); a.copy_recs(); yield 200; note('상태',a.root.title())
    a.toggle_favorite(); yield 100; a.toggle_topmost(); yield 50; a.toggle_topmost()
    # 크게 보기
    a.open_preview(ph[0]); yield 900; note('미리보기',a.preview is not None)
    c=a.preview if hasattr(a.preview,'event_generate') else a.root
    for k in '<Right> <Right> <Left> <Key-plus> <Key-plus> <Key-minus> r R h i i z w a <Key-1> <Key-0> <F1> <F1> <Down> <Up> f f <Tab> <Tab> <Prior> <Next> <Home> <End> t t'.split():
        try_(k,lambda:a.root.event_generate(k if k[0]=='<' else '<Key-%s>'%k)); yield 130
    for m in('fit','width','height','fill','orig'): try_(m,lambda:a._fit_set(m)); yield 80
    a._fit_set('fit'); a.show_menu(e,[a.preview['rec']]); note('사진의 회전 버튼','rot' not in a.preview or bool(a.preview['rot'].winfo_ismapped()))
    a._pv_zoom(1.5); a._pv_rotate(1); a._pv_flip(); yield 150
    for m in(a._fit_menu,a._ss_menu): m(a.root); yield 50
    a._pv_help(); yield 100; a._pv_help(); a._pv_toast('시험',100)
    # 도움말이 창 안에 들어가는지: 넘치면 휠로 끝까지, 아니면 휠은 다음 사진
    for sz in('1800x1500','1440x920','900x560'):
        a.root.geometry(sz); yield 400
        if a.preview['help'] is None: a._pv_help()
        yield 100; b=a.preview['help']; f=a.preview['frame']; r=a.preview['rec'].name
        for _ in range(20 if getattr(b,'over',False) else 1): a.root.event_generate('<MouseWheel>',delta=-120)
        yield 150; note('도움말 '+sz,[b.winfo_width()<=f.winfo_width() and b.winfo_height()<=f.winfo_height(),b.yview()[1]>.99,a.preview['rec'].name==r])
    a._pv_help(); a.root.geometry('1200x800'); yield 400
    a.ss_start(); yield 2600; a.ss_stop(); yield 100
    gi=[i for i,r in enumerate(g.recs) if r.ext=='.gif'][0]; a.close_preview(); yield 200; a.open_preview(gi); yield 900; a.close_preview(); yield 200
    a.find_dups(False); yield from wait(lambda:not a._job,15,'중복'); yield 200; note('중복',sorted(a.dup)); a.dup_select(); note('중복 선택',len(g.sel_set)); a.dup_close(); yield 100
    a.find_dups(True); yield from wait(lambda:not a._job,20,'비슷'); yield 200; note('비슷',sorted(a.dup)); a.dup_close(); yield 100
    g.clear_sel(); os.makedirs(W+'/ex'); ans['dir']=W+'/ex'; a.export_recs([r for r in a.records][:9]); yield from wait(lambda:not a._job,15,'내보내기'); yield 200
    note('내보냄',sorted(os.path.relpath(os.path.join(d,f),W) for d,_,fs in os.walk(W+'/ex') for f in fs))
    a._deep_var.set(False); a._deep_toggle(); yield from opened(a,0); note('하위 폴더 끔',st(a)); 
    a.open_sub(W+'\\data\\lib\\b'); yield from opened(a,0); note('폴더 안',st(a)); a.go_up(); yield from opened(a,0); note('위로',st(a))
    # 카드의 이름과 설명이 겹치거나 카드 밖으로 나가지 않는지 (폴더 타일과 사진)
    g.canvas.yview_moveto(0); g.render(); yield 100
    for nm,ls in(('폴더',g.zlayout),('사진',g.layout)):
        x,y,w,h=ls[0]; c=g.canvas
        b=sorted((c.bbox(i) for i in c.find_all() if c.type(i)=='text' and c.coords(i)[0]==x+12 and y+h<c.coords(i)[1]<y+h+g.CAP_H),key=lambda b:b[1])
        out.write('%s 글자 %s, 카드 아래 %s\n'%(nm,b,y+h+g.CAP_H)); note('글자 자리 '+nm,[len(b),b[0][3]<=b[1][1],b[1][3]<=y+h+g.CAP_H])
    a._deep_var.set(True); a._deep_toggle(); yield from opened(a,0)
    shutil.copy(W+'/data/lib/가 폴더/사진 01.jpg',W+'/data/lib/새로.jpg'); yield from wait(lambda:any(r.name=='새로.jpg' for r in a.records),10,'감시')
    os.remove(W+'/data/lib/새로.jpg'); yield from wait(lambda:all(r.name!='새로.jpg' for r in a.records),10,'감시2'); note('폴더 감시',len(a.records))
    for m in('recent_menu','more_menu'):
        x=getattr(a,m,None); 
        if x is not None: note(m,[z[0] if m=='more_menu' else 0 for z in menu(x)])
    if hasattr(a,'show_about'):
        a.show_about(); yield 300; w=a._about.win; a.show_about(); yield 100; note('정보 창',[w is a._about.win,w.title(),[x.cget('text') for x in w.winfo_children() if x.cget('text')]])
        w.event_generate('<Escape>'); yield 100; note('정보 창 닫음',a._about is None)
    if hasattr(a,'rescan_ask'): a.rescan_ask(); yield from opened(a,0); note('다시 스캔',[asked[-1][:2],len(a.records)])
    a.refresh(); yield from opened(a,0); note('새로고침',st(a)[:2]); a.show_recent_picker(''); yield 500; 
