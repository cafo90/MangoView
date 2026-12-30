# -*- coding: utf-8 -*-
"""창 프로그램을 사용자에게 보이지 않는 별도 데스크톱에서 돌린다: hidden.py 제한초 프로그램 인자…"""
import ctypes,sys,os,subprocess
from ctypes import wintypes as W
u=ctypes.WinDLL('user32'); k=ctypes.WinDLL('kernel32',use_last_error=True)
u.CreateDesktopW.restype=ctypes.c_void_p
name='mvtest_%d'%os.getpid(); h=u.CreateDesktopW(name,None,None,0,0x10000000,None)
if not h: sys.exit('desktop')
class SI(ctypes.Structure): _fields_=[('cb',W.DWORD),('r',W.LPWSTR),('d',W.LPWSTR),('t',W.LPWSTR)]+[(x,W.DWORD) for x in 'ABCDEFGH']+[('w',W.WORD),('x',W.WORD),('y',ctypes.c_void_p),('i',ctypes.c_void_p),('o',ctypes.c_void_p),('e',ctypes.c_void_p)]
class PI(ctypes.Structure): _fields_=[('p',ctypes.c_void_p),('t',ctypes.c_void_p),('pid',W.DWORD),('tid',W.DWORD)]
si=SI(); si.cb=ctypes.sizeof(si); si.d=name; pi=PI()
cmd=ctypes.create_unicode_buffer(subprocess.list2cmdline(sys.argv[2:]))
if not k.CreateProcessW(None,cmd,None,None,0,0x08000000,None,None,ctypes.byref(si),ctypes.byref(pi)): sys.exit('create %d'%ctypes.get_last_error())
k.WaitForSingleObject.argtypes=[ctypes.c_void_p,W.DWORD]
if k.WaitForSingleObject(pi.p,int(sys.argv[1])*1000)==258:
    k.TerminateProcess.argtypes=[ctypes.c_void_p,W.UINT]; k.TerminateProcess(pi.p,9); print('TIMEOUT')
