"""Temporary: compares the 2.0 build with this one."""
import json, os, shutil, statistics, subprocess, sys, time
from pathlib import Path
import ctypes
home=Path.home(); H=home/".hearth"
for i in range(600):
    f=home/".claude"/("skills/s%d/SKILL.md"%i if i<330 else "commands/c%d.md"%i if i<440 else "agents/a%d.md"%i)
    f.parent.mkdir(parents=True,exist_ok=True); f.write_text(f"---\nname: x{i}\ndescription: thing {i}\n---\n"+"text here\n"*600)
PS=r'''$all=Get-CimInstance Win32_Process; $ids=@($all|? Name -eq 'Hearth.exe'|% ProcessId); do{$n=$ids.Count;$ids=@($ids+@($all|?{$ids -contains $_.ParentProcessId}|% ProcessId)|Select -Unique)}while($ids.Count -gt $n)
$p=Get-Process -Id $ids -EA 0; "$([math]::Round(($p|Measure PrivateMemorySize64 -Sum).Sum/1MB)) $([math]::Round(($p|Measure WorkingSet64 -Sum).Sum/1MB)) $(($p|Measure CPU -Sum).Sum) $($ids.Count)"'''
def ps(c): return subprocess.run(["powershell","-NoProfile","-Command",c],capture_output=True,text=True).stdout.strip()
def one(exe,mini):
    (H/"config.json").unlink(missing_ok=True); t=time.time(); subprocess.Popen([exe])
    while not (H/"config.json").exists():
        time.sleep(.01)
        if time.time()-t>90: return "never"
    s=time.time()-t; out=[round(s,2)]
    if mini:
        time.sleep(15); a=ps(PS).split(); time.sleep(30); b=ps(PS).split()
        out+=[f"private {b[0]} MB, working {b[1]} MB, cpu/30s {float(b[2])-float(a[2]):.2f}s, procs {b[3]}"]
        u=ctypes.windll.user32; u.FindWindowW.restype=ctypes.c_void_p; w=u.FindWindowW(None,"Hearth"); u.ShowWindow(ctypes.c_void_p(w),6); time.sleep(20); c=ps(PS).split()
        out+=[f"minimised private {c[0]} working {c[1]} (hwnd {bool(w)})"]
        u.ShowWindow(ctypes.c_void_p(w),9); time.sleep(5)
    subprocess.run(["taskkill","/IM","Hearth.exe","/F","/T"],capture_output=True); time.sleep(3); return out
for r in range(2):
    for name,exe in (("2.0",sys.argv[1]),("new",sys.argv[2])):
        print("SPEED",name,[one(exe,i==3) for i in range(4)],flush=True)
log=H/"hearth.log"; print("LOG",log.read_text() if log.exists() else "")
for d in sys.argv[1:]: print("SIZE",sum(f.stat().st_size for f in Path(d).parent.rglob("*") if f.is_file())/1e6)
