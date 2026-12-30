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
