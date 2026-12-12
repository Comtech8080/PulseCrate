"""Read-only Xtendamix history discovery; download links remain on provider site."""
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin,urlsplit,parse_qs
from datetime import datetime

BASE="https://xtendamix.com/download"
class HistoryParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows=[]; self.links=[]; self.row=None; self.cell=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=="tr": self.row={"cells":[],"links":[]}
        elif tag in ("td","th") and self.row is not None:
            self.cell={"label":attrs.get("data-label",attrs.get("class","")),"text":""}
        elif tag=="a" and attrs.get("href"):
            link={"href":attrs["href"],"title":attrs.get("title",""),"rel":attrs.get("rel","")}
            self.links.append(link)
            if self.row is not None: self.row["links"].append(link)
    def handle_data(self,data):
        if self.cell is not None: self.cell["text"]+=" "+data
    def handle_endtag(self,tag):
        if tag in ("td","th") and self.cell is not None and self.row is not None:
            self.cell["text"]=" ".join(self.cell["text"].split())
            self.row["cells"].append(self.cell); self.cell=None
        elif tag=="tr" and self.row is not None:
            self.rows.append(self.row);self.row=None;self.cell=None

def date_value(value):
    value=" ".join(str(value or "").split()).strip()
    value=re.sub(r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s+", "", value, flags=re.I)
    value=re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", value, flags=re.I)
    value=re.sub(r"\s+at\s+", " ", value, flags=re.I)
    # History uses abbreviated years, e.g. Jul 09, '20.
    value=re.sub(r"(?<=,\s)['’‘](\d{2})\b", r"\1", value)
    try:
        return datetime.fromisoformat(value.replace("Z","+00:00")).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%b %d, %y","%B %d, %y","%b %d %y","%d %b %y","%Y-%m-%d","%Y/%m/%d","%b %d, %Y","%B %d, %Y","%d %b %Y","%d %B %Y","%d %b, %Y","%d %B, %Y","%b %d %Y","%B %d %Y","%m/%d/%Y","%m-%d-%Y","%d/%m/%Y","%d-%m-%Y"):
        for suffix in ("", " %H:%M:%S", " %H:%M", " %I:%M %p", " %I:%M:%S %p"):
            try: return datetime.strptime(value,fmt+suffix).date().isoformat()
            except ValueError: pass
    return ""

# Xtendamix's existing download codes encode the original resolution.
QUALITY_CODES={**dict.fromkeys("abcdx","SD"),**dict.fromkeys("efghy","720p"),**dict.fromkeys("ijklz","1080p")}

def normalize_quality(value):
    value=str(value or "").strip()
    if re.search(r"\b(?:2160p?|4k|uhd)\b",value,re.I): return "2160p"
    if re.search(r"\b1080(?:p|i)?\b",value,re.I): return "1080p"
    if re.search(r"\b720p?\b",value,re.I): return "720p"
    if re.search(r"\b480p?\b",value,re.I): return "480p"
    if re.search(r"\bsd\b",value,re.I): return "SD"
    return value

def history_download_url(row):
    video_id=str(row.get("video_id") or "").lower()
    if not re.fullmatch(r"[a-f0-9]{24}",video_id): return ""
    code=str(row.get("download_code") or "").lower()
    if code not in QUALITY_CODES:
        quality=normalize_quality(row.get("quality") or row.get("version"))
        version=str(row.get("version") or "").upper()
        if version not in ("CS","CE","DS","DE","RS"):
            text=version.lower()
            version="RS" if "remix" in text else ("D" if "dirty" in text else "C")+("E" if "extended" in text else "S") if ("clean" in text or "dirty" in text) and ("extended" in text or "single" in text) else ""
        code=next((c for c,q in QUALITY_CODES.items() if q==quality and c in {"CS":"aei","DS":"bfj","CE":"cgk","DE":"dhl","RS":"xyz"}.get(version,"")),"")
    return f"https://xtendamix.com/videos/ID/{video_id}/download?ver={code}" if code else ""

def parse_page(page,url,versions):
    parser=HistoryParser();parser.feed(page)
    rows=[];headers=[];pages=set()
    for row in parser.rows:
        cells=row["cells"]; texts=[c["text"] for c in cells]
        if not row["links"]:
            if any(re.search(r"artist|title|track|download.*date",x,re.I) for x in texts): headers=texts
            continue
        fields={}
        for idx,c in enumerate(cells):
            label=(c["label"]+" "+(headers[idx] if idx<len(headers) else "")).lower()
            for key,pattern in (("artist","artist"),("title","title|track|song"),("date","date|downloaded"),("version","version|edit"),("quality","quality|resolution")):
                if re.search(pattern,label) and c["text"]: fields[key]=c["text"]
        # Prefer the actual re-download link over title/detail anchors.
        direct=[link for link in row["links"] if re.search(r"/videos/ID/[a-f0-9]{24}/download\?",link["href"],re.I)]
        for link in direct or row["links"]:
            target=urljoin(url,link["href"]); p=urlsplit(target)
            if p.scheme!="https" or p.hostname!="xtendamix.com": continue
            match=re.search(r"/videos/ID/([a-f0-9]{24})(?:/|$)",p.path,re.I)
            if not match: continue
            ver=parse_qs(p.query).get("ver",[""])[0].lower()
            code=versions.get(ver) or versions.get(ver.upper()) or ""
            title=fields.get("title","");artist=fields.get("artist","")
            if not title:
                title=link["title"]
            if not title: continue
            date=fields.get("date","") or next((x for x in texts if date_value(x)),"")
            rows.append({"video_id":match.group(1).lower(),"title":title,"artist":artist,"version":code or fields.get("version",""),"quality":QUALITY_CODES.get(ver) or normalize_quality(fields.get("quality") or fields.get("version","")),"download_code":ver if ver in QUALITY_CODES else "","original_download_date":date,"date_sort":date_value(date),"url":"https://xtendamix.com/videos/ID/"+match.group(1).lower(),"source_page":url})
    for link in parser.links:
        target=urljoin(url,link["href"]); p=urlsplit(target)
        if p.scheme=="https" and p.hostname=="xtendamix.com" and (p.path=="/download" or re.fullmatch(r"/download/page/\d+/?",p.path)) and (p.query or p.path!="/download"):
            pages.add(target.split("#")[0])
    for row in rows: row["download_url"]=history_download_url(row)
    return rows,pages

def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKD",str(value or "")).casefold() if c.isalnum())

def library_index(tracks):
    index={}
    for track in tracks:
        if not track.get("missing") and track.get("media_type")=="video":
            titles=index.setdefault(norm(track.get("artist")),{})
            title=norm(track.get("title"))
            titles.setdefault(title,[]).append(track)
    return index

def match_track(row,tracks):
    title=norm(row["title"]);artist=norm(row["artist"])
    if not title or not artist:return "review",None
    candidates=(tracks if isinstance(tracks,dict) else library_index(tracks)).get(artist,{})
    labels={"CS":"cleansingle","CE":"cleanextended","DS":"dirtysingle","DE":"dirtyextended","RS":"remixservice"}
    version=labels.get(row["version"])
    if not version:return "review",None
    matches=[]
    for name in dict.fromkeys([title+version,title if title.endswith(version) else ""]):
        if name:matches.extend(candidates.get(name,[]))
    if matches:
        # Prefer an approved match, then stable database ID. Do not guess by
        # title alone when the requested edit is not known.
        matches.sort(key=lambda t:(not bool(t.get("approved",True)),t.get("id") or 0))
        track=matches[0]
        return ("found" if track.get("approved",True) else "pending"),track.get("id")
    if title in candidates:return "review",None
    return "missing",None

def match_status(row,tracks):
    return match_track(row,tracks)[0]
