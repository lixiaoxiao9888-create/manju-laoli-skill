#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only cross-stage text trace checker; flags candidates for human review."""
import argparse,re,sys
from difflib import SequenceMatcher
from pathlib import Path
if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
Q=re.compile(r'[“"]([^”"]{2,})[”"]'); C=re.compile(r'\[镜头\s*([0-9]+)\]'); X=re.compile(r'(?:交给|递给|接过|放下|拿起|拾起|丢下|掉落|换到|转交|打碎|摔碎|打开|关上|点亮|熄灭|拔出|收起|脱下|穿上|受伤|流血|倒地|起身)')
def norm(s):return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]','',s)
def rd(p):return Path(p).read_text(encoding='utf-8-sig')
def cov(a,b):
 a,b=norm(a),norm(b)
 if not a or not b:return 0.0
 # Longest exact contiguous span protects against punctuation and adjacent shot splitting.
 best=SequenceMatcher(None,a,b,autojunk=False).find_longest_match(0,len(a),0,len(b)).size
 return max(best/len(a),SequenceMatcher(None,a,b,autojunk=False).ratio())
def find_line(text,phrase):
 return next((n for n,line in enumerate(text.splitlines(),1) if phrase in line),None)
def audit(s,b,f):
 issues=[];sq=Q.findall(s);bq=Q.findall(b);fq=Q.findall(f)
 for i,q in enumerate(sq,1):
  for label,pool,txt in [('分镜',bq,b),('投喂稿',fq,f)]:
   if any(norm(q) in norm(x) or norm(x) in norm(q) for x in pool):continue
   best=max(((cov(q,x),x) for x in pool),default=(0,''))
   if best[0]>=0.72:issues.append(('INFO','DIALOGUE_POSSIBLE_PARAPHRASE',f'剧本台词#{i}在{label}可能有改写（相似度候选 {best[0]:.0%}），请人工对照：{q}'))
   else:issues.append(('MAJOR','DIALOGUE_NOT_FOUND',f'剧本台词#{i}未在{label}找到可靠对应（最佳候选 {best[0]:.0%}）：{q}'))
 ids=[int(x) for x in C.findall(b)]
 if not ids:issues.append(('INFO','NO_EXPLICIT_SHOT_IDS','分镜无[镜头N]编号，无法自动追踪'))
 else:
  dup=sorted({x for x in ids if ids.count(x)>1});g=[x for x in range(min(ids),max(ids)+1) if x not in ids]
  if dup:issues.append(('MINOR','DUPLICATE_SHOT_IDS',f'重复镜号：{dup}'))
  if g:issues.append(('MINOR','SHOT_ID_GAPS',f'镜号缺口：{g}，需确认是否有意删镜'))
 # State-change candidates report explicit line location, never interpret keywords as proof of continuity.
 for label,txt in [('分镜',b),('投喂稿',f)]:
  for n,line in enumerate(txt.splitlines(),1):
   if X.search(line):issues.append(('INFO','STATE_CHANGE_REVIEW',f'{label}第{n}行含状态变化动作，需核对入口/变化/出口台账及触发镜头：{line.strip()[:100]}'))
 return issues,(len(sq),len(bq),len(fq),len(ids))
def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--script',required=True);ap.add_argument('--storyboard',required=True);ap.add_argument('--feed',required=True);ap.add_argument('--report');a=ap.parse_args();issues,c=audit(rd(a.script),rd(a.storyboard),rd(a.feed))
 out=['# 漫剧跨阶段文本追踪审校','','检查级别：文本；未进行图像/视频核验。',f'计数：剧本/分镜/投喂引号片段 {c[0]}/{c[1]}/{c[2]}；显式镜号 {c[3]}。','']
 if issues:out+=['## 待复核问题','']+[f'- **{sev} / {code}**：{msg}' for sev,code,msg in issues]
 else:out+=['未发现本工具覆盖的问题。']
 hard=any(s in ('BLOCKER','MAJOR') for s,_,_ in issues);out+=['',f'## 结论：{"REVISE" if hard else "PASS_WITH_LIMITS"}','','本工具只检查文本线索；状态变化逐项人工比对入口/变化/出口台账。改写台词候选不得自动视为等价。未核对图像或视频。'];report='\n'.join(out);print(report)
 if a.report:Path(a.report).write_text(report+'\n',encoding='utf-8')
 return int(hard)
if __name__=='__main__':raise SystemExit(main())

