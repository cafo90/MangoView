# zip과 창: zip 재생/삭제/풀기, 캐시 옮기기, 가져오기와 이름 겹침, 원격/주소 창
def steps(a):
    import zipfile
    g=a.grid; yield from opened(a,0); note('zip',st(a))
    a.open_preview(0); yield 700; a._nav_preview(1); yield 400; a.close_preview(); yield 200
    vi=lambda:[i for i,r in enumerate(g.recs) if r.ext=='.mp4'][0]
    a.open_preview(vi()); yield 1500; note('zip 재생',a._player is not None and a._player.position()>.2); note('zip 자막',a._sub_track() is not None); a.close_preview(); yield 300
    a.open_zip(W+'\\data\\눌린.zip'); yield 300; yield from opened(a,0); note('눌린',st(a)); a.open_preview(vi()); yield 2000; note('눌린 재생',a._player is not None and a._player.position()>.2); a.close_preview(); yield 400
    a.extract_all(); yield 500; yield from wait(lambda:not a._extracting,15,'풀기'); yield 500; note('풀기',a.extracted)
    g.sel_set.clear(); g.sel_set.add(1); g.sel=1; n=g.recs[1].name; a.delete_selected(); yield 1500; yield from opened(a,0); note('zip에서 삭제',[n in zipfile.ZipFile(W+'/data/눌린.zip').namelist(),len(a.records)])
    # 캐시 창, 위치 옮기기, 한도
    a.show_cache(); yield 500; c=a._cachewin; c.set_disk(512); c.set_mem(512); yield 200; c.pick() if not ans.update(dir=W+'\\newcache') and not os.makedirs(W+'/newcache') else 0
    yield 400; yield from wait(lambda:not a._moving,20,'캐시 옮기기'); yield 600; note('캐시 위치',[os.path.isdir(W+'/newcache/MangoViewCache'),json.load(open(CF+'cache.json')).get('dir','').replace(W,''),sorted(x.split('_')[0] for x in os.listdir(W+'/newcache/MangoViewCache'))])
    yield from opened(a,0); note('옮긴 뒤',st(a)[:2]); c=a._cachewin
    if c: c.read(); yield 300; c.close()
    yield from opened(a,0); a.open_preview(vi()); yield 1500; note('옮긴 뒤 재생',a._player is not None and a._player.position()>.2); a.close_preview(); yield 300
    a.clear_cache(); yield 1200; yield from opened(a,0); note('캐시 비우기',st(a)[:2])
    # 폴더: 끌어 놓기 결과(가져오기, 이름 겹침), 탐색기 도우미
    a.open_zip(W+'\\data\\lib'); yield 300; yield from opened(a,0); os.makedirs(W+'/in'); shutil.copy(W+'/data/lib/가 폴더/사진 01.jpg',W+'/in/새 파일.jpg'); shutil.copy(W+'/data/lib/가 폴더/사진 02.jpg',W+'/in/사진 00.jpg')
    a.take_in([W+'\\in\\새 파일.jpg'],W+'\\data\\lib',True); yield 1500; note('가져오기',os.path.exists(W+'/data/lib/새 파일.jpg'))
    a.take_in([W+'\\in\\사진 00.jpg'],W+'\\data\\lib',True); yield 1500; w=[x for x in a.root.winfo_children() if isinstance(x,tk.Toplevel)]; note('겹침 창',len(w))
    import gc; cd=[o for o in gc.get_objects() if type(o).__name__=='ClashDialog']; note('ClashDialog',len(cd))
    if cd: cd[0].go('rename'); yield 1200
    note('겹침 뒤',sorted(x for x in os.listdir(W+'/data/lib') if '00' in x))
    # 창들
    a.show_remote(); yield 400; r=a._remwin; note('원격 창',r is not None); r.connect(); yield 400; r.close(); yield 100
    a.ask_llm_addr(a.root); yield 300; L=[x for x in a.root.winfo_children() if isinstance(x,tk.Toplevel)]; note('주소 창',len(L)); 
    import gc
    dl=[o for o in gc.get_objects() if type(o).__name__=='LlmAddrDialog']; dl[0].test(); yield 900; dl[0].save(); yield 1500
    for x in [o for o in gc.get_objects() if type(o).__name__=='LlmAddrDialog' and o.win.winfo_exists()]: x.close()
    note('drop',str(try_('drop_plan',lambda:G('drop_plan').__code__.co_varnames[:4])))
    G('_dnd_selftest')(a.root,a); yield 900
    e=Ev(); e.widget=g; a.show_zip_menu(e,g.ztiles[0]) if g.ztiles else None; yield 100; note('타일 팁',str(a.zip_tip(g.ztiles[0])).replace(W,'') if g.ztiles else 0)
    a.open_zip(W+'\\data\\묶음.zip'); yield 300; yield from opened(a,0); a.go_back(); yield 300; yield from opened(a,0); note('뒤로',st(a)[:2])
    # 파일 연결: drive.py가 IV_ASSOC으로 정한 시험용 키에만 쓴다
    if hasattr(a,'show_assoc'):
        import winreg as wr; S=sys.modules['mango.assoc']; assert 'MangoViewTest' in S.ROOT
        def tree(k):
            try: h=wr.OpenKey(wr.HKEY_CURRENT_USER,k)
            except OSError: return None
            n=wr.QueryInfoKey(h); return {**{wr.EnumValue(h,i)[0]:str(wr.EnumValue(h,i)[1]).replace(sys.executable,'EXE').replace(S.ROOT,'ROOT') for i in range(n[1])},**{'/'+x:tree(k+'\\'+x) for x in [wr.EnumKey(h,i) for i in range(n[0])]}}
        S._put(S.CLASSES+'\\.png\\OpenWithProgids','Other.png','')      # 남의 등록은 남아야 한다
        a.show_assoc(); yield 300; w=a._assocwin; note('연결 처음',sorted(x for x,v in w.vars.items() if v.get()))
        for x,v in w.vars.items(): v.set(x in('.jpg','.png','.zip'))
        w.apply(); yield 100; note('연결 등록',[tree(S.ROOT),w.state.cget('text'),w.note.cget('text')])
        w.vars['.zip'].set(False); w.apply(); yield 100; note('연결 빼기',sorted(S.registered()))
        S._put(S.CAP,'Exe',W+'\\없는.exe'); S._put(S.CLASSES+'\\MangoView.jpg\\shell\\open\\command','','옛것'); S.repair(); note('연결 고치기',tree(S.CLASSES+'\\MangoView.jpg'))
        w.close(); a.show_assoc(); yield 200; w=a._assocwin; note('연결 다시 열기',sorted(x for x,v in w.vars.items() if v.get()))
        w.drop(); yield 100; note('연결 해제',[tree(S.ROOT),w.note.cget('text')]); w.close(); S._drop_tree(S.ROOT); S._drop_empty('Software\\MangoViewTest')
        note('파일로 켜기',[[str(x).replace(W,'') for x in S.split_target(W+p)] for p in('\\data\\lib\\사진 05.jpg','\\data\\묶음.zip','\\data\\lib','\\없음.jpg')])
        a._warming=True; a.args.focus='사진 05.jpg'; a.zip_path=W+'\\data\\lib'; a._on_boot(a.zip_path,None); yield 300; yield from opened(a,0); note('켜자마자 크게',a.preview and a.preview['rec'].name); a.close_preview(); yield 200
