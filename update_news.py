# -*- coding: utf-8 -*-
"""
what's in my tray! — 매일 아침 news.js 자동 업데이트
GitHub Actions가 매일 실행합니다. (설정: .github/workflows/update-news.yml)
필요한 것: GitHub 저장소 Secrets에 GEMINI_API_KEY 등록
"""
import json, os, re, sys, time, datetime, urllib.request, urllib.error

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


def pick_model():
    """사용 가능한 모델 중 최신 Flash(Lite·preview 제외)를 고른다."""
    if MODEL:
        return MODEL
    try:
        res = http_json(f"{BASE}/models?pageSize=200&key={API_KEY}")
        names = [m["name"].split("/")[-1] for m in res.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)]
        if flash:
            flash.sort(key=lambda n: float(re.search(r"gemini-(\d+(?:\.\d+)?)", n).group(1)))
            return flash[-1]
        if "gemini-flash-latest" in names:
            return "gemini-flash-latest"
    except Exception as e:
        print("모델 목록을 못 가져옴:", e)
    return "gemini-flash-latest"


def ask_gemini(model, prompt):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],               # 실시간 구글 검색으로 근거 찾기
        "generationConfig": {"temperature": 0.4},
    }
    res = http_json(f"{BASE}/models/{model}:generateContent?key={API_KEY}", body)
    parts = res["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts)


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


# ---------------------------------------------------------------- 카테고리별 지시
COMMON = f"""오늘은 {TODAY_KO}({TODAY})이야. 구글 검색으로 오늘(없으면 최근 24~48시간) 한국 기준 실제 뉴스를 찾아서 정리해 줘.
규칙:
- 반드시 실제로 존재하는 기사만 사용. 지어내지 말 것.
- url은 검색으로 확인한 원문 기사 주소만. 확실하지 않으면 "".
- 요약·키워드·정리는 news에 넣은 기사 내용만 근거로.
- 한국어로, 아래 JSON 형식 하나만 출력. 설명 문장이나 다른 글은 쓰지 말 것.
- news 기사 형식: {{"title": 기사 제목, "summary": 1~2문장 요약, "source": 언론사, "date": "YYYY-MM-DD", "url": 원문 링크}}
- summary 카드 형식: {{"title": 주제(15자 이내), "subtitle": "기사 N건 · 언론사", "text": 핵심 1~2문장(70자 이내), "url": 대표 기사 링크}}
"""

TASKS = {
    "fashion": COMMON + """
분야: 패션 (트렌드·브랜드·셀럽 스타일)
출력 JSON:
{"keywords": ["#키워드" 3~5개],
 "celebs": [오늘 패션 기사·SNS에서 화제인 셀럽 이름 3~6명],
 "summary": [주제별 정리 카드 4~6개],
 "notes": [오늘의 스타일 메모 2~3개 {"title": 제목, "text": 1~2문장, "url": 관련 기사 링크}],
 "blogs": [요즘 뜨는 브랜드 3~8개 {"title": 브랜드 이름, "summary": 왜 화제인지 1~2문장, "source": 근거 언론사, "date": "YYYY-MM-DD", "url": 관련 기사 링크}],
 "news": [패션 기사 5~10개, 최신순]}""",
    "economy": COMMON + """
분야: 경제 (금리·물가·환율·증시·기업·부동산)
출력 JSON:
{"keywords": ["#키워드" 3~5개],
 "overview": 오늘 경제 뉴스 전체 총평 1~2문장(60자 이내),
 "summary": [주제별 정리 카드 4~6개],
 "news": [경제 기사 5~10개, 가장 중요한 기사를 맨 앞에]}""",
    "politics": COMMON + """
분야: 정치 (국회·정부·외교·선거). 특정 정당·인물을 편들지 말고 사실만 중립적으로.
출력 JSON:
{"keywords": ["#키워드" 3~5개],
 "overview": 오늘 정치 뉴스 전체 총평 1~2문장(60자 이내, 중립적으로),
 "summary": [주제별 정리 카드 4~6개],
 "news": [정치 기사 5~10개, 가장 중요한 기사를 맨 앞에]}""",
    "society": COMMON + """
분야: 사회 (생활·교육·노동·사건사고·날씨·보건)
출력 JSON:
{"keywords": ["#키워드" 3~5개],
 "overview": 오늘 사회 뉴스 전체 총평 1~2문장(60자 이내),
 "summary": [주제별 정리 카드 4~6개],
 "news": [사회 기사 5~10개, 가장 중요한 기사를 맨 앞에]}""",
    "marketing": COMMON + """
분야: 마케팅 (광고·캠페인·브랜딩·소비자 트렌드·유통)
출력 JSON:
{"keywords": ["#키워드" 3~5개],
 "overview": 오늘 마케팅 뉴스 전체 총평 1~2문장(60자 이내),
 "summary": [주제별 정리 카드 4~6개],
 "news": [마케팅 기사 5~10개, 최신순]}""",
}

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
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2}}
        for attempt in range(3):
            try:
                res = http_json(f"{BASE}/models/{model}:generateContent?key={API_KEY}", body)
                text = "".join(x.get("text", "") for x in res["candidates"][0]["content"]["parts"])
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
        for k in ("question", "method", "findings", "implication"):
            if s.get(k):
                item[k] = s[k]
        if not any(k in item for k in ("question", "method", "findings", "implication")):
            item["summary"] = "초록이 공개되지 않아 요약은 원문(DOI 링크)에서 확인해 주세요."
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
    header = ("// what's in my tray! — 뉴스 데이터 (GitHub Actions가 매일 아침 자동 업데이트)\n"
              f"// 마지막 업데이트: {TODAY}\n"
              "// 마케팅 papers = 최근 7일 발행 SSCI 마케팅 논문 (Crossref 서지 + 초록 기반 요약)\n\n")
    body = "window.NEWS_DATA = " + json.dumps(data, ensure_ascii=False, indent=2) + ";\n"
    open(NEWS_FILE, "w", encoding="utf-8").write(header + body)


def main():
    if not API_KEY:
        sys.exit("GEMINI_API_KEY가 없어요. 저장소 Settings > Secrets and variables > Actions에 등록해 주세요.")
    model = pick_model()
    print("사용 모델:", model)
    old = load_old()
    new = dict(old)
    ok_count = 0
    for key, prompt in TASKS.items():
        result = None
        for attempt in range(3):
            try:
                result = extract_json(ask_gemini(model, prompt))
                break
            except Exception as e:
                print(f"[{key}] 시도 {attempt + 1} 실패: {e}")
                time.sleep(10 * (attempt + 1))
        if not isinstance(result, dict) or not result.get("news"):
            print(f"[{key}] 이번에는 건너뜀 → 어제 내용 유지")
            continue
        result = fix_links(result)
        if key == "marketing" and isinstance(old.get(key), dict):   # 논문 칸은 아래 논문 단계에서 따로 갱신
            for f in ("papers", "papers_week"):
                if f in old[key]:
                    result[f] = old[key][f]
        for field in KEEP.get(key, []):                 # 직접 관리하는 칸은 그대로
            if isinstance(old.get(key), dict) and field in old[key]:
                result[field] = old[key][field]
        new[key] = result
        ok_count += 1
        print(f"[{key}] 완료: 기사 {len(result.get('news', []))}개")
        time.sleep(3)
    # 이번 주 SSCI 논문 (최근 7일)
    try:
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
