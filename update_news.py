# -*- coding: utf-8 -*-
"""
what's in my tray! — 매일 아침 news.js 자동 업데이트
GitHub Actions가 매일 실행합니다. (설정: .github/workflows/update-news.yml)
필요한 것: GitHub 저장소 Secrets에 GEMINI_API_KEY 등록
"""
import json, os, re, sys, time, datetime, html, urllib.request, urllib.error

API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODEL = os.environ.get("GEMINI_MODEL", "").strip()          # 비워 두면 최신 Flash 모델을 자동 선택
NEWS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "news.js")
BASE = "https://generativelanguage.googleapis.com/v1beta"

KST = datetime.timezone(datetime.timedelta(hours=9))
TODAY = datetime.datetime.now(KST).strftime("%Y-%m-%d")
TODAY_KO = datetime.datetime.now(KST).strftime("%Y년 %m월 %d일")


# ---------------------------------------------------------------- Gemini 호출
def http_json(url, body=None, timeout=180):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


PREFERRED = ["gemini-4-hydrogen"]          # 빠르고 저렴한 Gemini 4 기본 모델 (구글 권장)
_working = {}


def pick_models():
    """써 볼 모델 순서: Gemini 4 Hydrogen → 최신 Flash → flash-latest. 실패하면 다음 모델로 넘어감."""
    if MODEL:
        return [MODEL]
    names = []
    try:
        res = http_json(f"{BASE}/models?pageSize=300&key={API_KEY}")
        names = [m["name"].split("/")[-1] for m in res.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
    except Exception as e:
        print("모델 목록을 못 가져옴:", e)
    order = [m for m in PREFERRED if not names or m in names]
    flash = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)]
    flash.sort(key=lambda n: float(re.search(r"gemini-(\d+(?:\.\d+)?)", n).group(1)), reverse=True)
    order += flash + ["gemini-flash-latest"]
    seen = []
    for m in order:
        if m not in seen:
            seen.append(m)
    return seen


def pick_model():
    return pick_models()


def _generate(model, body):
    res = http_json(f"{BASE}/models/{model}:generateContent?key={API_KEY}", body)
    cands = res.get("candidates") or []
    if not cands:
        raise RuntimeError("빈 응답: " + json.dumps(res.get("promptFeedback", {}), ensure_ascii=False)[:200])
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise RuntimeError("글이 없는 응답 (finishReason: %s)" % cands[0].get("finishReason"))
    return text


def _err_body(e):
    try:
        return e.read().decode("utf-8", "ignore")[:300].replace("\n", " ")
    except Exception:
        return ""


_dead = set()     # 이번 실행에서 못 쓰는 모델


def generate(models, body):
    """쓸 수 있는 모델로 생성. 사용량 제한(429)이면 기다렸다 다시, 권한·없는 모델이면 다음 모델로."""
    order = ([_working["m"]] if _working.get("m") else []) + [m for m in models if m != _working.get("m")]
    last = None
    for m in order:
        if m in _dead:
            continue
        for attempt in range(3):
            try:
                out = _generate(m, body)
                if _working.get("m") != m:
                    print("  사용 모델:", m)
                _working["m"] = m
                return out
            except urllib.error.HTTPError as e:
                last = e
                msg = _err_body(e)
                print(f"  {m} 오류 HTTP {e.code}: {msg}")
                if e.code in (429, 500, 502, 503, 504):
                    wait = 35 * (attempt + 1)
                    if e.code == 429 and ("per day" in msg.lower() or "PerDay" in msg):
                        print(f"  {m} 오늘 사용량 소진 → 다음 모델"); _dead.add(m); break
                    print(f"  {wait}초 기다렸다가 다시 시도"); time.sleep(wait); continue
                _dead.add(m); break                  # 400/401/403/404: 이 모델은 못 씀
            except Exception as e:
                last = e
                print(f"  {m} 응답 문제: {type(e).__name__}: {e}")
                time.sleep(5)
        # 다음 모델로
    raise last or RuntimeError("쓸 수 있는 모델이 없어요")


def ask_gemini(models, prompt):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],               # 실시간 구글 검색으로 근거 찾기
        "generationConfig": {"temperature": 0.4},
    }
    return generate(models, body)


def extract_json(text):
    text = re.sub(r"```(?:json)?", "", text)
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e < 0:
        raise ValueError("JSON을 찾지 못함")
    return json.loads(text[s:e + 1])


# ---------------------------------------------------------------- 링크 확인
def check_url(url):
    """실제로 열리는 링크만 남긴다. 구글 검색 경유 링크는 최종 주소로 바꾼다."""
    if not isinstance(url, str) or not re.match(r"^https?://", url):
        return ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (news-tray bot)"})
        with urllib.request.urlopen(req, timeout=12) as r:
            if r.status >= 400:
                return ""
            return r.geturl()
    except urllib.error.HTTPError as e:
        # 일부 언론사는 봇 접속을 403으로 막지만 링크 자체는 정상인 경우가 많음
        return url if e.code in (401, 403, 429) and "grounding-api-redirect" not in url else ""
    except Exception:
        return ""


def fix_links(obj):
    if isinstance(obj, list):
        return [fix_links(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = check_url(v) if k == "url" else fix_links(v)
        return out
    return obj


# ---------------------------------------------------------------- 뉴스 가져오기 (RSS)
# 실제 기사 목록은 언론사 RSS에서 가져오고, 제미나이는 정리만 함 → 검색 기능 없이도 동작, 가짜 기사·링크 없음
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote

def gnews(q):
    return "https://news.google.com/rss/search?q=" + quote(q + " when:1d") + "&hl=ko&gl=KR&ceid=KR:ko"

FEEDS = {
    "fashion":   [gnews("패션 트렌드"), gnews("패션 브랜드"), gnews("셀럽 패션"), gnews("공항패션"), gnews("신상 출시 가방 신발")],
    "economy":   ["https://www.yna.co.kr/rss/economy.xml", gnews("경제")],
    "politics":  ["https://www.yna.co.kr/rss/politics.xml", gnews("정치")],
    "society":   ["https://www.yna.co.kr/rss/society.xml", gnews("사회")],
    "marketing": [gnews("마케팅"), gnews("광고 캠페인"), gnews("브랜드 마케팅")],
}
NAMES = {"fashion": "패션", "economy": "경제", "politics": "정치", "society": "사회", "marketing": "마케팅"}


def strip_html(s):
    s = html.unescape(html.unescape(s or ""))              # &apos; 같은 기호를 원래 글자로
    s = re.sub(r"<[^>]+>", " ", s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def fetch_feed(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (news-tray bot)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    out = []
    for it in root.iter("item"):
        title = strip_html(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        source = strip_html(src_el.text) if src_el is not None and src_el.text else ""
        if not source and " - " in title:                     # 구글 뉴스: "제목 - 언론사"
            title, source = title.rsplit(" - ", 1)
        elif source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        if not source and "yna.co.kr" in url:
            source = "연합뉴스"
        desc = strip_html(it.findtext("description"))
        if desc.startswith(title):
            desc = desc[len(title):].strip(" -")
        date = ""
        try:
            date = parsedate_to_datetime(it.findtext("pubDate")).astimezone(KST).strftime("%Y-%m-%d")
        except Exception:
            pass
        if re.search(r"이 시각 헤드라인|^\[(포토|게시판|인사|부고|날씨|그래픽|표)\]|^\[?오늘의 주요", title):
            continue                                       # 기사 목록·사진·인사 같은 건 빼요
        if title and link.startswith("http"):
            out.append({"title": title, "source": source, "date": date, "url": link, "desc": desc[:500]})
    return out


def collect(key, limit=40, per_source=6):
    """여러 RSS에서 기사를 모아, 한 언론사가 목록을 독차지하지 않게 언론사별로 번갈아 섞어요."""
    by_src, seen = {}, set()
    for url in FEEDS[key]:
        try:
            items = fetch_feed(url)
            print(f"[{key}] {url[:60]}… {len(items)}건")
        except Exception as e:
            print(f"[{key}] RSS 실패 {url[:60]}…: {e}")
            continue
        for a in items:
            k = re.sub(r"\W", "", a["title"])[:40]
            if k in seen:
                continue
            seen.add(k)
            by_src.setdefault(a["source"] or "기타", []).append(a)
    for lst in by_src.values():                             # 언론사 안에서는 최신순
        lst.sort(key=lambda a: a["date"], reverse=True)
        del lst[per_source:]
    # 기사 많은 언론사부터가 아니라 골고루: 한 바퀴에 언론사마다 1개씩
    queues = sorted(by_src.values(), key=lambda l: l[0]["date"] if l else "", reverse=True)
    arts = []
    while len(arts) < limit and any(queues):
        for q in queues:
            if q and len(arts) < limit:
                arts.append(q.pop(0))
    print(f"[{key}] 언론사 {len(by_src)}곳에서 {len(arts)}건")
    return arts


def build_prompt(key, arts):
    lst = [{"id": i, "title": a["title"], "source": a["source"], "date": a["date"], "desc": a["desc"]} for i, a in enumerate(arts)]
    extra = ""
    if key == "fashion":
        extra = ('\n "celebs": [기사 제목·설명에 실제로 이름이 나온 셀럽 3~6명. 없으면 빈 배열],'
                 '\n "notes": [오늘의 스타일 메모 2~3개 {"title": 제목, "text": 1~2문장, "id": 근거 기사 id}],'
                 '\n "brands": [기사에 실제로 나온 화제 브랜드 3~8개 {"name": 브랜드 이름, "reason": 왜 화제인지 1~2문장, "id": 근거 기사 id}],')
    else:
        extra = '\n "overview": 오늘 ' + NAMES[key] + ' 뉴스 전체 총평 1~2문장(60자 이내' + (', 중립적으로' if key == "politics" else '') + '),'
    return (f"오늘은 {TODAY_KO}이야. 아래는 오늘 {NAMES[key]} 분야 실제 기사 목록(제목·언론사·설명)이야.\n"
            "이 목록만 근거로 정리해 줘. 목록에 없는 사실이나 숫자는 절대 지어내지 마.\n"
            + ("정치는 특정 정당·인물을 편들지 말고 사실만 중립적으로.\n" if key == "politics" else "")
            + "아래 JSON 하나만 출력해:\n{"
            + '\n "keywords": ["#키워드" 3~5개],'
            + extra
            + '\n "summary": [주제별 정리 카드 4~6개 {"title": 주제(15자 이내), "text": 핵심 1~2문장(70자 이내), "ids": [관련 기사 id들]}],'
            + '\n "picks": [가장 중요한 기사 6~10개 {"id": 기사 id, "summary": 제목·설명 기반 1~2문장 요약, "points": [기사 내용을 정리한 핵심 3줄. 각 줄은 한 문장. 제목·설명에 있는 사실만 쓰고 없는 숫자·사실은 지어내지 말 것]}] (중요한 순서, 여러 언론사가 골고루 섞이게, 같은 언론사는 최대 2개)'
            + "\n}\n\n기사 목록:\n" + json.dumps(lst, ensure_ascii=False))


def mentioned(name, arts):
    text = " ".join(a["title"] + " " + a["desc"] for a in arts)
    return bool(name) and name.replace(" ", "") in text.replace(" ", "")


def assemble(key, arts, r):
    art = lambda i: arts[i] if isinstance(i, int) and 0 <= i < len(arts) else None
    news = []
    for p in r.get("picks", []):
        a = art(p.get("id"))
        if a and all(a["url"] != n["url"] for n in news) and sum(n["source"] == a["source"] for n in news) < 2:
            pts = [str(x).strip() for x in (p.get("points") or []) if str(x).strip()][:3]
            news.append({"title": a["title"], "summary": p.get("summary") or a["desc"][:80], "points": pts,
                         "source": a["source"], "date": a["date"], "url": a["url"]})
    for a in arts:                                          # 6개가 안 되면 실제 기사로 채움
        if len(news) >= 6:
            break
        if all(a["url"] != n["url"] for n in news) and sum(n["source"] == a["source"] for n in news) < 2:
            news.append({"title": a["title"], "summary": a["desc"][:80], "source": a["source"], "date": a["date"], "url": a["url"]})
    for a in arts:                                          # 언론사가 적은 날엔 제한 없이 채움
        if len(news) >= 6:
            break
        if all(a["url"] != n["url"] for n in news):
            news.append({"title": a["title"], "summary": a["desc"][:80], "source": a["source"], "date": a["date"], "url": a["url"]})
    summary = []
    for s in r.get("summary", []):
        ids = [i for i in (s.get("ids") or []) if art(i)]
        srcs = sorted({arts[i]["source"] for i in ids if arts[i]["source"]})
        summary.append({"title": s.get("title", ""), "text": s.get("text", ""),
                        "subtitle": f"기사 {len(ids)}건" + (f" · {srcs[0]}" + (" 외" if len(srcs) > 1 else "") if srcs else ""),
                        "url": arts[ids[0]]["url"] if ids else ""})
    out = {"keywords": [k if str(k).startswith("#") else "#" + str(k) for k in r.get("keywords", [])][:5],
           "summary": summary, "news": news}
    if key == "fashion":
        out["celebs"] = [c for c in r.get("celebs", []) if mentioned(c, arts)][:6]
        out["notes"] = [{"title": n.get("title", ""), "text": n.get("text", ""),
                         "url": (art(n.get("id")) or {}).get("url", "")} for n in r.get("notes", [])][:3]
        out["blogs"] = [{"title": b.get("name", ""), "summary": b.get("reason", ""),
                         "source": (art(b.get("id")) or {}).get("source", ""), "date": (art(b.get("id")) or {}).get("date", ""),
                         "url": (art(b.get("id")) or {}).get("url", "")}
                        for b in r.get("brands", []) if mentioned(b.get("name", ""), arts)][:8]
    else:
        out["overview"] = r.get("overview", "")
    return out


# ---------------------------------------------------------------- 내 블로그 글감 추천
# 내 네이버 블로그 RSS에서 최근 글 제목을 읽어, 그 말투·형식에 맞춰 오늘의 글감을 추천해요
MY_BLOG_ID = "nangchang_"
TOPIC_TYPES = ["위시리스트", "오늘의 키워드", "검색 잘 되는 카테고리", "셀럽"]


def my_blog_titles(limit=25):
    url = f"https://rss.blog.naver.com/{MY_BLOG_ID}.xml"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (news-tray bot)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            root = ET.fromstring(r.read())
    except Exception as e:
        print("[블로그] RSS 실패:", e)
        return []
    out = []
    for it in root.iter("item"):
        title = strip_html(it.findtext("title"))
        cat = strip_html(it.findtext("category"))
        desc = strip_html(it.findtext("description"))[:400]   # 글 앞부분 (말투 참고용)
        if title:
            out.append({"title": title, "category": cat, "desc": desc})
    print(f"[블로그] 내 글 제목 {len(out)}개")
    return out[:limit]


def blog_topics(models, arts, fashion):
    mine = my_blog_titles()
    global _MY_BLOG
    _MY_BLOG = mine
    lst = [{"id": i, "title": a["title"], "source": a["source"], "desc": a["desc"][:160]} for i, a in enumerate(arts)]
    style = "\n".join(f"- [{m['category']}] {m['title']}" if m["category"] else f"- {m['title']}" for m in mine) \
        or "(제목을 못 가져옴 — 일반적인 네이버 패션 블로그 후기 제목 형식으로)"
    prompt = (f"오늘은 {TODAY_KO}이야. 나는 네이버에서 패션 블로그(내돈내산 후기, 협찬 후기, 코디, 맛집 등)를 운영해.\n"
              "아래는 내가 실제로 쓴 블로그 글 제목들이야. 괄호·이모지·띄어쓰기·말투·길이·브랜드명 쓰는 방식까지 이 제목들 형식을 그대로 따라 해 줘.\n"
              f"\n[내 블로그 제목들]\n{style}\n\n"
              f"[오늘 패션 키워드] {', '.join(fashion.get('keywords', []))}\n"
              f"[오늘 기사에 나온 셀럽] {', '.join(fashion.get('celebs', [])) or '없음'}\n"
              "\n아래 오늘 패션 기사 목록을 근거로, 내가 오늘 쓰면 네이버에서 검색 유입이 잘 될 만한 글감을 종류별로 1개씩, 총 4개 추천해 줘.\n"
              "- 위시리스트: 기사에 나온 신상·인기 아이템으로 '사고 싶은 것/위시리스트' 글\n"
              "- 오늘의 키워드: 오늘 패션 키워드를 활용한 글\n"
              "- 검색 잘 되는 카테고리: 네이버 패션에서 꾸준히 검색이 많은 카테고리(예: 가방, 신발, 코트, 가디건, 데일리룩, 출근룩, 하객룩 등 계절에 맞게)로 쓰는 글\n"
              "- 셀럽: 기사에 실제로 나온 셀럽의 착장·아이템 정보 글 (기사에 셀럽이 없으면 다른 종류로 대체)\n"
              "규칙: 기사에 없는 가격·숫자·사실은 지어내지 마. 셀럽·브랜드 이름은 기사에 실제로 나온 것만.\n"
              "JSON 하나만 출력해:\n"
              '{"topics": [{"type": 위 종류 이름 중 하나, "title": 내 블로그 형식 그대로 쓴 추천 제목, '
              '"hook": 무엇을 쓰면 좋을지 1문장(50자 이내), "tags": [네이버에서 함께 검색될 키워드 3~5개], "id": 근거 기사 id}]}\n\n'
              "기사 목록:\n" + json.dumps(lst, ensure_ascii=False))
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"}}
    r = extract_json(generate(models, body))
    art = lambda i: arts[i] if isinstance(i, int) and 0 <= i < len(arts) else None
    out = []
    for tp in r.get("topics", []):
        if not tp.get("title"):
            continue
        if tp.get("type") == "셀럽" and not any(mentioned(c, arts) and c in tp["title"] for c in fashion.get("celebs", [])):
            continue                                       # 기사에 없는 셀럽이면 버림
        out.append({"type": tp.get("type", ""), "title": tp["title"], "text": tp.get("hook", ""),
                    "tags": ["#" + str(x).lstrip("#").replace(" ", "") for x in (tp.get("tags") or [])][:5],
                    "url": (art(tp.get("id")) or {}).get("url", "")})
    out = out[:4]
    if out:
        time.sleep(15)
        try:
            blog_drafts(models, out, arts, mine)
        except Exception as e:
            print("[블로그 초안] 실패:", e)
    return out


_MY_BLOG = []


def blog_drafts(models, topics, arts, mine):
    """추천 글감마다 내 블로그 말투로 쓴 초안을 붙여요."""
    samples = "\n\n".join(f"제목: {m['title']}\n앞부분: {m['desc']}" for m in mine[:8] if m.get("desc")) \
        or "(내 글을 못 가져옴 — 친근한 네이버 패션 블로그 후기 말투로)"
    lst = [{"i": i, "type": tp["type"], "title": tp["title"], "hook": tp["text"], "tags": tp["tags"],
            "article": next(({"title": a["title"], "desc": a["desc"]} for a in arts if a["url"] == tp["url"]), None)}
           for i, tp in enumerate(topics)]
    prompt = ("나는 네이버 패션 블로그를 운영해. 아래는 내가 실제로 쓴 글의 제목과 앞부분이야. "
              "말투(어미·이모지·줄바꿈·인사말·문단 길이)를 최대한 그대로 따라 해 줘.\n\n"
              f"[내 글 샘플]\n{samples}\n\n"
              "아래 글감마다 내가 바로 다듬어 올릴 수 있는 블로그 초안을 써 줘.\n"
              "- 구성: 인사/도입 → 본문(소제목 2~3개, 소제목 앞에 이모지나 ▶ 같은 표시) → 마무리 인사 → 맨 끝 해시태그 한 줄\n"
              "- 길이: 600~900자, 문단 사이 빈 줄\n"
              "- 근거 기사에 있는 사실만 쓰고, 가격·사이즈·착용감처럼 내가 직접 확인해야 하는 부분은 "
              "[가격 확인] [내 착용 사진] [사이즈 정보]처럼 대괄호 자리 표시로 남겨 둬. 내가 샀다거나 입어 봤다고 지어내지 마.\n"
              "JSON 하나만 출력해: {\"drafts\": [{\"i\": 글감 번호, \"body\": 초안 전체(줄바꿈은 \\n)}]}\n\n"
              "글감:\n" + json.dumps(lst, ensure_ascii=False))
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json", "maxOutputTokens": 8192}}
    r = extract_json(generate(models, body))
    n = 0
    for d in r.get("drafts", []):
        i = d.get("i")
        if isinstance(i, int) and 0 <= i < len(topics) and str(d.get("body", "")).strip():
            topics[i]["draft"] = str(d["body"]).strip()
            n += 1
    print(f"[블로그 초안] {n}개")


# ---------------------------------------------------------------- 이번 주 SSCI 마케팅 논문
# 논문 목록·서지 정보는 Crossref(DOI 공식 등록처)에서 가져오고, 제미나이는 초록 요약만 함 → 가짜 논문 방지
# 저널을 바꾸고 싶으면 이 목록만 고치면 됨 (이름, ISSN들)
JOURNALS = [
    ("Journal of Marketing",                        ["0022-2429", "1547-7185"]),
    ("Journal of Marketing Research",               ["0022-2437", "1547-7193"]),
    ("Journal of Consumer Research",                ["0093-5301", "1537-5277"]),
    ("Marketing Science",                           ["0732-2399", "1526-548X"]),
    ("Journal of the Academy of Marketing Science", ["0092-0703", "1552-7824"]),
    ("Journal of Consumer Psychology",              ["1057-7408", "1532-7663"]),
    ("International Journal of Research in Marketing", ["0167-8116"]),
    ("Journal of Retailing",                        ["0022-4359"]),
    ("Journal of Interactive Marketing",            ["1094-9968"]),
    ("Journal of Advertising",                      ["0091-3367", "1557-7805"]),
    ("Psychology & Marketing",                      ["0742-6046", "1520-6793"]),
    ("Journal of Business Research",                ["0148-2963"]),
    ("Journal of Retailing and Consumer Services",  ["0969-6989"]),
    ("European Journal of Marketing",               ["0309-0566"]),
]
MAX_PAPERS = 8
WEEK_START = (datetime.datetime.now(KST) - datetime.timedelta(days=6)).strftime("%Y-%m-%d")


def crossref_week(issn):
    url = ("https://api.crossref.org/journals/" + issn + "/works?rows=20&sort=published&order=desc"
           "&filter=from-pub-date:" + WEEK_START + ",until-pub-date:" + TODAY + ",type:journal-article"
           "&select=DOI,title,author,container-title,published,abstract")
    req = urllib.request.Request(url, headers={"User-Agent": "news-tray/1.0 (weekly paper digest)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode("utf-8")).get("message", {}).get("items", [])


def clean_abstract(a):
    a = re.sub(r"<[^>]+>", " ", a or "")
    a = re.sub(r"\s+", " ", a).strip()
    return re.sub(r"^(Abstract|ABSTRACT)\s*", "", a)


def fetch_week_papers():
    found, seen = [], set()
    for rank, (jname, issns) in enumerate(JOURNALS):
        items = []
        for issn in issns:
            try:
                items = crossref_week(issn)
                if items:
                    break
            except Exception as e:
                print(f"[논문] {jname} ({issn}) 조회 실패: {e}")
        for it in items:
            doi = (it.get("DOI") or "").lower()
            title = " ".join(it.get("title") or []).strip()
            if not doi or not title or doi in seen:
                continue
            if re.search(r"\b(erratum|corrigendum|editorial|retraction|correction)\b", title, re.I):
                continue
            seen.add(doi)
            authors = [a.get("family") or a.get("name") or "" for a in it.get("author", [])]
            authors = [a for a in authors if a]
            author_str = (authors[0] + " et al.") if len(authors) > 2 else " & ".join(authors)
            dp = (it.get("published") or {}).get("date-parts", [[None]])[0]
            date = "-".join(f"{x:02d}" if i else str(x) for i, x in enumerate(dp) if x) if dp and dp[0] else ""
            found.append({"title": title, "authors": author_str, "journal": jname, "year": date,
                          "url": "https://doi.org/" + doi, "abstract": clean_abstract(it.get("abstract")), "_rank": rank})
        time.sleep(1)
    # 초록 있는 논문 우선, 그다음 저널 순서
    found.sort(key=lambda p: (0 if p["abstract"] else 1, p["_rank"]))
    return found[:MAX_PAPERS]


def summarize_papers(model, papers):
    todo = [{"i": i, "title": p["title"], "journal": p["journal"], "abstract": p["abstract"][:3000]}
            for i, p in enumerate(papers) if p["abstract"]]
    sums = {}
    if todo:
        prompt = ("아래는 이번 주 발행된 마케팅 분야 학술 논문들의 제목과 초록이야. 각 논문을 한국어로 요약해 줘.\n"
                  "규칙: 초록에 있는 내용만 근거로 쓰고, 초록에 없는 내용(표본 수, 결과 등)은 지어내지 말 것. 모르면 빈 문자열.\n"
                  "각 항목은 1~2문장, 60자 이내. 아래 JSON 하나만 출력:\n"
                  '{"items":[{"i":번호,"question":"연구 질문","method":"연구 방법","findings":"핵심 결과","implication":"시사점"}]}\n\n'
                  + json.dumps(todo, ensure_ascii=False))
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}}
        for attempt in range(2):
            try:
                text = generate(model, body)
                for it in extract_json(text).get("items", []):
                    sums[int(it.get("i", -1))] = it
                break
            except Exception as e:
                print(f"[논문] 요약 시도 {attempt + 1} 실패: {e}")
                time.sleep(10 * (attempt + 1))
    out = []
    for i, p in enumerate(papers):
        s = sums.get(i, {})
        item = {k: p[k] for k in ("title", "authors", "journal", "year", "url")}
        if p.get("abstract"):
            item["abstract"] = p["abstract"][:2500]                     # 크게 보기 창에 원문 초록 표시
        for k in ("question", "method", "findings", "implication"):
            if s.get(k):
                item[k] = s[k]
        if not any(k in item for k in ("question", "method", "findings", "implication")):
            item["summary"] = ("한국어 요약을 만들지 못했어요. '크게 보기'에서 원문 초록을 확인해 주세요." if p.get("abstract")
                               else "초록이 공개되지 않아 요약은 원문(DOI 링크)에서 확인해 주세요.")
        out.append(item)
    return out


KEEP = {}


# ---------------------------------------------------------------- news.js 읽기/쓰기
def load_old():
    try:
        src = open(NEWS_FILE, encoding="utf-8").read()
        s, e = src.find("{", src.find("window.NEWS_DATA")), src.rfind("}")
        return json.loads(src[s:e + 1])
    except Exception as e:
        print("기존 news.js를 못 읽음(새로 만듦):", e)
        return {}


def save(data):
    header = ("// what's in my tray! — 뉴스 데이터 (GitHub Actions가 매일 아침 자동 업데이트: 연합뉴스·구글뉴스 RSS + Gemini 정리)\n"
              f"// 마지막 업데이트: {TODAY}\n"
              "// 마케팅 papers = 최근 7일 발행 SSCI 마케팅 논문 (Crossref 서지 + 초록 기반 요약)\n\n")
    body = "window.NEWS_DATA = " + json.dumps(data, ensure_ascii=False, indent=2) + ";\n"
    open(NEWS_FILE, "w", encoding="utf-8").write(header + body)


def main():
    if not API_KEY:
        sys.exit("GEMINI_API_KEY가 없어요. 저장소 Settings > Secrets and variables > Actions에 등록해 주세요.")
    model = pick_models()
    print("모델 후보:", ", ".join(model))
    old = load_old()
    new = dict(old)
    ok_count = 0
    for key in FEEDS:
        arts = collect(key)
        if not arts:
            print(f"[{key}] 기사를 못 가져옴 → 어제 내용 유지")
            continue
        body = {"contents": [{"role": "user", "parts": [{"text": build_prompt(key, arts)}]}],
                "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}}
        result = None
        for attempt in range(2):
            try:
                result = assemble(key, arts, extract_json(generate(model, body)))
                break
            except Exception as e:
                print(f"[{key}] 정리 시도 {attempt + 1} 실패: {type(e).__name__}: {e}")
                time.sleep(20)
        if result is None:                                  # 제미나이가 실패해도 실제 기사 목록은 넣음
            result = assemble(key, arts, {})
            print(f"[{key}] 제미나이 정리 실패 → 기사 목록만 넣음")
        if key == "fashion":
            time.sleep(15)
            try:
                result["blog_topics"] = blog_topics(model, arts, result)
                print(f"[블로그 글감] {len(result['blog_topics'])}개")
            except Exception as e:
                print("[블로그 글감] 실패 → 어제 글감 유지:", e)
                if isinstance(old.get(key), dict) and old[key].get("blog_topics"):
                    result["blog_topics"] = old[key]["blog_topics"]
        if key == "marketing" and isinstance(old.get(key), dict):
            for f in ("papers", "papers_week"):
                if f in old[key]:
                    result[f] = old[key][f]
        new[key] = result
        ok_count += 1
        print(f"[{key}] 완료: 기사 {len(result['news'])}개, 정리 카드 {len(result['summary'])}개, 키워드 {len(result['keywords'])}개")
        time.sleep(15)                                      # 무료 키 분당 제한을 피하려고 간격 두기
    # 이번 주 SSCI 논문 (최근 7일)
    try:
        time.sleep(15)
        papers = fetch_week_papers()
        if papers:
            new.setdefault("marketing", {})
            if not isinstance(new["marketing"], dict):
                new["marketing"] = {}
            new["marketing"]["papers"] = summarize_papers(model, papers)
            new["marketing"]["papers_week"] = WEEK_START[5:].replace("-", ".") + " ~ " + TODAY[5:].replace("-", ".")
            ok_count += 1
            print(f"[논문] {len(papers)}편 정리 완료")
        else:
            print("[논문] 이번 주 새 논문을 찾지 못함 → 기존 내용 유지")
    except Exception as e:
        print("[논문] 실패 → 기존 내용 유지:", e)
    if ok_count == 0:
        sys.exit("모든 카테고리가 실패해서 news.js를 바꾸지 않았어요.")
    new["updated"] = TODAY
    save(new)
    print(f"news.js 저장 완료 (성공 {ok_count}개 항목)")


if __name__ == "__main__":
    main()
