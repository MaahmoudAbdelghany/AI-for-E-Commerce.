# SDD skills & deferrals consistency checker
import argparse,datetime as dt,re,sys,tempfile
from pathlib import Path
BASE,MAX_ALL,MAX_SK,D,F=223028,133816,8192,dt.date,re.findall
PROD=set("mission tech architecture roadmap sdd-profile deferrals backlog/README plan requirements validation review phase-overview launch-review".split())
SKIP=tuple(f"{x}/" for x in "ops guides backlog phases features launch-reviews decisions archive".split())
FLOOR="security|privacy|pii|secret|cve|cost|hallucination|grounding|http 500|gate|legal floor".split("|")

def parse_fm(txt):
 m=re.match(r"^\ufeff?---\r?\n(.*?)\r?\n---",txt,16)
 if not m:return {}
 fm,cur={},None
 for l in m.group(1).splitlines():
  km=re.match(r"^([\w-]+):\s*(.*)$",l)
  if km:
   cur,v=km.group(1),km.group(2).strip()
   if v[:1] in (">","|"):fm[cur]=""
   else:fm[cur],cur=v.strip("'\""),None
  elif cur and l.strip():fm[cur]=f"{fm[cur]} {l.strip()}".strip()
  elif l.strip():cur=None
 return fm

def check_dir(root):
 errs,sk=[],0;e=errs.append
 tot=sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
 msg=f"Baseline {BASE:,}B, Current {tot:,}B, Reduction {(BASE-tot)/BASE*100:.1f}%"
 if tot>MAX_ALL:e(f"{msg} > {MAX_ALL:,}B")
 for md in sorted(root.rglob("*.md")):
  r,txt=md.relative_to(root),md.read_text("utf-8")
  if len(r.parts)==2 and md.name=="SKILL.md":
   sk+=1;sz,fm=md.stat().st_size,parse_fm(txt)
   if sz>MAX_SK:e(f"{r}: {sz}>{MAX_SK}")
   if not(fm.get("name") and fm.get("description")):e(f"{r}: fm")
   elif fm["name"]!=md.parent.name:e(f"{r}: name!=dir")
  lo,f=txt.lower(),False
  errs+=[f"{r}: stale {b}" for b in ("stop 1 architecture review","zero technical deferrals") if b in lo]
  if "Open (imported)" in txt and "Deferred (human-approved)" not in txt:e(f"{r}: missing Deferred (human-approved)")
  for ln,l in enumerate(txt.splitlines(),1):
   if l.lstrip().startswith(("```","~~~")):f=not f;continue
   if f:continue
   for t in F(r"\[[^\]]+\]\(\s*([^)\s]+)",l):
    if "<" not in t and ">" not in t and not re.match(r"^(?:[a-z]+://|mailto:|#)",t,2):
     p=t.split("#",1)[0]
     if p and not(md.parent/p).resolve().exists():e(f"{r}:{ln}: link {t}")
   ll=l.lower();opt="optional" in ll or "if present" in ll
   for sp in F(r"spec/([\w./-]+)\.md",l):
    if not opt and "YYYY" not in sp and sp not in PROD and not sp.startswith(SKIP):e(f"{r}:{ln}: spec/{sp}.md")
 if not sk:e("No */SKILL.md")
 return int(bool(errs)),errs,msg

def audit_def(path,cap=10,today=None):
 if not path.is_file():return 1,["Missing file"]
 today,ls=today or D.today(),path.read_text("utf-8").splitlines()
 req=set("id|severity|category|reason|owner|expiry|approved by".split("|"))
 sp=lambda l:[x.strip() for x in l.strip("| \t").split("|")]
 hi,cols=-1,[]
 for i,l in enumerate(ls):
  c=[x.lower() for x in sp(l)]
  if req<=set(c):hi,cols=i,c;break
 if hi<0:return 1,["No header"]
 rows,errs=[],[]
 for i in range(hi+1,len(ls)):
  s=ls[i].strip()
  if not s.startswith("|"):
   if rows or (i>hi+1 and s):break
   continue
  cs=sp(s)
  if i==hi+1 and set("".join(cs))<=set("-:"):continue
  if len(cs)!=len(cols):return 1,[f"L{i+1}: cols"]
  rows.append((i+1,dict(zip(cols,cs))))
 if len(rows)>cap:errs.append(f"Count {len(rows)}>{cap}")
 for ln,r in rows:
  t=r["id"] or f"L{ln}"
  errs+=[f"{t}: empty {k}" for k in ("id","owner","expiry","approved by") if not r[k]]
  if r["severity"].lower()!="minor":errs.append(f"{t}: sev")
  if any(k in r["category"].lower() for k in FLOOR):errs.append(f"{t}: floor")
  try:
   if r["expiry"] and D.fromisoformat(r["expiry"])<today:errs.append(f"{t}: exp")
  except ValueError:errs.append(f"{t}: bad date")
 return int(bool(errs)),errs

def self_test():
 h="|ID|Severity|Category|Reason|Owner|Expiry|Approved By|\n|---|---|---|---|---|---|---|\n"
 r=lambda s="Minor",c="Docs",e="2026-06-15",a="ok":f"|D-1|{s}|{c}|R|u|{e}|{a}|\n"
 cs=[("valid_2",r()*2,10,0),("over_cap",r()*3,2,1),("expired",r(e="2026-05-31"),10,1),("bad_sev",r("Blocker")+r("Major"),10,1),("floor_cve",r(c="Security/CVE"),10,1),("no_approver",r(a=""),10,1)]
 with tempfile.TemporaryDirectory() as d:
  for n,txt,cap,exp in cs:
   p=Path(d)/f"{n}.md";p.write_text(h+txt,"utf-8")
   rc,_=audit_def(p,cap,D(2026,6,1))
   print(f"{n}: {'PASS' if rc==exp else 'FAIL'}")
   if rc!=exp:return 1
 return 0

def main():
 ap=argparse.ArgumentParser();A=ap.add_argument
 A("--skills-dir",type=Path,default=Path(__file__).resolve().parents[2])
 A("--deferrals",type=Path);A("--cap",type=int,default=10)
 A("--today",type=D.fromisoformat);A("--self-test",action="store_true")
 a=ap.parse_args()
 if a.self_test:return self_test()
 if a.deferrals:rc,errs=audit_def(a.deferrals,a.cap,a.today);msg="Deferrals PASS"
 else:rc,errs,msg=check_dir(a.skills_dir);print(msg);msg="Skills PASS"
 print("\n".join(f"ERROR: {x}" for x in errs) if rc else msg,file=sys.stderr if rc else sys.stdout)
 return rc

if __name__=="__main__":raise SystemExit(main())
