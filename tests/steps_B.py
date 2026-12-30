# 동영상과 자막: 재생, 대사 목록, 번역(가짜 서버), 음성 인식(tiny 모델), 대사 검색, 진단 창
def steps(a):
    g=a.grid; yield from opened(a,0); note('열기',st(a)[:2]); ix=lambda n:[i for i,r in enumerate(g.recs) if r.fname==n][0]
    note('영상',[(r.name,r.width,r.height,round(r.exif.get('duration') or 0,1),str(r.exif.get('subs'))) for r in a.records if r.ext in('.mp4','.mkv')])
    a.open_preview(ix('영상.mp4')); yield 1800; p=a._player; note('재생',[p is not None,p and round(p.duration,1),p and p.position()>.3])
    yield from wait(lambda:a._sub_track() is not None,6,'자막'); t=a._sub_track(); note('자막 줄',[str(c) for c in list(t.cues())[:9]])
    a._cue_toggle(); yield 900; note('목록',a._cue_shown()); 
    a._cue_scroll(2) if a._cue_scroll.__code__.co_argcount==2 else None; yield 100
    a._sub_menu(a.root); a._ss_menu(a.root); yield 100
    e=Ev(); e.widget=g; a.show_menu(e,[a.preview['rec']]); q=a.preview
    if 'rot' in q: note('동영상의 바',[bool(q['rot'].winfo_ismapped()),[bool(q[k].winfo_ismapped()) for k in('vsub','son','clist','vseek')],q['vseek'].winfo_width()>150])
    for k in 's s [ ] m m k k j l <Key-5> <space> <space> <Right> <Alt-Up> <Alt-Down> <Alt-Left> <Alt-Insert> <Alt-Delete>'.split():
        k={'[':'<Key-bracketleft>',']':'<Key-bracketright>'}.get(k,k); try_(k,lambda:a.root.event_generate(k if k[0]=='<' else '<Key-%s>'%k)); yield 150
    ans['dir']=W; os.makedirs(W+'/shot'); ans['dir']=W+'/shot'; a._shot_save(); yield 900; note('장면',[x.split('.')[-1] for x in os.listdir(W+'/shot')]+asked[-1:])
    a._v_drag(6.0); yield 200; a._v_skip(2); yield 200; a._tip_hover(Ev()) if a._tip_hover.__code__.co_argcount==2 else None; yield 700; a._tip_hide()
    # 번역: 가짜 서버가 답한다
    yield from wait(lambda:(lambda d:d is not None and len(d.data.ko)>=3)(getattr(a._player,'trans',None)),14,'번역'); tr=getattr(a._player,'trans',None); note('번역',tr and sorted(set(tr.data.ko.values())))
    a.close_preview(); yield 300
    a.open_preview(ix('내장.mkv')); yield 2500; note('내장 자막',[a._sub_track() is not None]); a._cue_apply(); yield 900; a.close_preview(); yield 300
    # 진짜 음성 인식 (tiny, CPU)
    a.make_subs([r for r in a.records if r.fname=='말소리.mp4']); yield 100
    b=a._batch; yield from wait(lambda:not b.is_alive(),50,'음성 인식'); yield 900
    f=[os.path.join(d,x) for d,_,fs in os.walk(CF+'speech') for x in fs]; note('음성 인식 결과',[json.load(open(x,encoding='utf-8')) for x in f if x.endswith('.json')])
    a.open_preview(ix('말소리.mp4')); yield 1500; a._speech_choose(); yield 1500; note('인식 자막',[str(c) for c in list(a._sub_track().cues())[:9]])
    a._sub_menu(a.root); ans['save']=W+'/o.srt'; a._speech_save() if a._speech_save.__code__.co_argcount==1 else None; yield 300; note('srt',os.path.exists(W+'/o.srt') and open(W+'/o.srt',encoding='utf-8-sig').read())
    a.close_preview(); yield 300; a.show_dialog(); yield 600; d=a._dialog; v=[x for x in vars(d).values() if isinstance(x,tk.StringVar)]; 
    if v: v[0].set('점심')
    yield 200; d.search(); yield 1200; note('대사 검색',[str(x)[:120].replace(W,'') for x in (getattr(d,'hits',None) or getattr(d,'found',None) or getattr(d,'rows',[]))][:6]); d.close()
    a.jump_to('말소리.mp4',3.0); yield 1200; note('jump',a._player is not None and a._player.position()>=2.5); a.close_preview(); yield 200
    note('표시',[str(a.marks.get(r)) if hasattr(a,'marks') and hasattr(a.marks,'get') else '' for r in a.records if r.ext=='.mp4'])
    a.retranslate_names(); yield 1500; a._batch_results() if a._batch_results.__code__.co_argcount==1 else None; yield 200
    a.show_doctor(); yield 4500; note('진단 창',a._doctor is not None); a._doctor.copy(); a._doctor.close(); yield 200
    # TinyASR로 바꿔 다시 듣고, 되돌린다 (이 기능이 없던 커밋에서는 건너뛴다)
    if hasattr(a,'_speech_model'):
        a.open_preview(ix('말소리.mp4')); yield 1500; a._speech_choose(); yield 500
        a._sp_model.set('tinyasr'); a._speech_model(); yield from wait(lambda:a._sp_task is None,20,'모델 바꾸기')
        S=G('SPEECH'); note('TinyASR 모델',[S.model,S.ready(),json.load(open(CF+'tune.json')).get('model')])
        a._speech_lang(''); d=a._player.speech_data; yield from wait(lambda:d.full(a._player.duration),40,'TinyASR'); yield 300
        note('TinyASR 자막',[d.lang]+[str(c) for c in d.track.cues()]); a._sub_menu(a.root); a.close_preview(); yield 300
        a.show_doctor(); yield 3000; note('TinyASR 진단',[r for r in a._doctor.rows if '음성' in r[1]]); a._doctor.close(); yield 200
        a.open_preview(ix('말소리.mp4')); yield 1200; a._sp_model.set('small'); a._speech_model(); yield from wait(lambda:a._sp_task is None,20,'되돌리기'); note('되돌림',S.model); a.close_preview(); yield 200
