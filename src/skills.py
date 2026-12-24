# -*- coding: utf-8 -*-
"""应用技能（few-shot 提示）：skills/*.md

文件格式：
  第一行：`match: 关键词1, 关键词2, ...`（逗号分隔，不区分大小写；匹配前台窗口标题 + 用户指令）
  其余：给模型的技能说明（尽量短：快捷键 / 操作要点）。
匹配命中时把技能拼进 system prompt（最多 MAX_SKILLS 条，按命中关键词数排序）。
"""
import os

MAX_SKILLS = 2
MAX_CHARS = 1400


def parse_skill_text(name, text):
    keys = []
    body_lines = []
    started = False
    for ln in (text or "").lstrip("﻿").splitlines():
        s = ln.strip()
        if not started:
            if s.lower().startswith("match:"):
                keys = [k.strip() for k in s[6:].split(",") if k.strip()]
                continue
            if not s or s.startswith("#"):
                continue  # 跳过开头空行 / 标题行
            started = True
        body_lines.append(ln)
    body = "\n".join(body_lines).strip()
    if not keys:
        keys = [name]
    return {"name": name, "keys": keys, "body": body}


def load_skills(skills_dir):
    out = []
    try:
        names = sorted(n for n in os.listdir(skills_dir) if n.lower().endswith(".md"))
    except Exception:
        return out
    for n in names:
        try:
            with open(os.path.join(skills_dir, n), "r", encoding="utf-8") as f:
                out.append(parse_skill_text(os.path.splitext(n)[0], f.read()))
        except Exception:
            continue
    return out


def match_skills(skills, haystack):
    hay = (haystack or "").casefold()
    if not hay:
        return []
    hit = []
    for s in skills:
        score = sum(1 for k in s["keys"] if k and k.casefold() in hay)
        if score:
            hit.append((score, s))
    hit.sort(key=lambda x: -x[0])
    return [s for _, s in hit[:MAX_SKILLS]]


def render_skills(skills):
    parts = []
    for s in skills:
        body = (s.get("body") or "")[:MAX_CHARS]
        if body:
            parts.append("[%s]\n%s" % (s["name"], body))
    return "\n\n".join(parts)


def build_system_prompt(base_prompt, skills):
    block = render_skills(skills)
    if not block:
        return base_prompt
    return (base_prompt.rstrip()
            + "\n\nAPP SKILLS (apply when relevant; they only add tips - the command syntax above still rules):\n"
            + block + "\n")


def resolve_skills_dir(cfg, app_dir=None, resource_dir=None):
    rel = str((cfg or {}).get("skills_dir") or "skills")
    if os.path.isabs(rel):
        return rel
    try:
        import paths
        app = app_dir or paths.APP_DIR
        res = resource_dir or paths.RESOURCE_DIR
    except Exception:
        app = os.getcwd()
        res = app
    cand = os.path.join(app, rel)
    if os.path.isdir(cand):
        return cand
    alt = os.path.join(res, rel)
    return alt if os.path.isdir(alt) else cand
