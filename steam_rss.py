import os, json, time, re, html, hashlib, email.utils
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

ROOT = Path("feeds")
STATE = Path("state.json")
FEEDS = {"new":"steam_new_store","updates":"steam_store_updates"}
FEED_TITLES = {"new":"Steam 新規ストア公開","updates":"Steam 発売・日本語対応情報"}
API = "https://api.steampowered.com/IStoreService/GetAppList/v1/"
DETAIL = "https://store.steampowered.com/api/appdetails"
DEADLINE = 0
LAST = 0
class Deferred(Exception): pass

def get(url, params):
    global LAST
    if time.monotonic()+20>DEADLINE: raise Deferred()
    time.sleep(max(0, LAST+1-time.monotonic()))
    try:
        with urlopen(Request(url+"?"+urlencode(params),headers={"User-Agent":"steam-rss-v2"}),timeout=15) as r:
            return json.load(r)
    except Exception as e:
        if getattr(e,"code",None)==429: raise Deferred() from None
        raise RuntimeError("Steam request failed: "+type(e).__name__) from None
    finally: LAST=time.monotonic()

def app_list(since):
    p={"key":os.environ["STEAM_WEB_API_KEY"],"include_games":"true","include_dlc":"false","include_software":"false","include_videos":"false","include_hardware":"false","max_results":50000}
    if since: p["if_modified_since"]=since
    rows={}; cursor=0
    while True:
        r=get(API,{**p,"last_appid":cursor})["response"]
        for a in r.get("apps",[]): rows[str(a["appid"])]=int(a.get("last_modified",0))
        if not r.get("have_more_results"): return rows
        nxt=int(r["last_appid"])
        if nxt<=cursor: raise RuntimeError("invalid pagination")
        cursor=nxt

def snapshot(d):
    release=d.get("release_date") or {}
    languages=d.get("supported_languages")
    ja=None if languages is None else bool(re.search(r"\bJapanese\b|日本語",html.unescape(re.sub("<[^>]+>","",languages)),re.I))
    genres=d.get("genres")
    early=None if genres is None else any(str(g.get("id"))=="70" or g.get("description")=="Early Access" for g in genres)
    coming=release.get("coming_soon")
    phase="upcoming" if coming is True else ("early" if early else "released") if coming is False and early is not None else None
    return {"date":release.get("date"),"ja":ja,"phase":phase}

def changes(old,new):
    if not old: return []
    out=[]
    a,b=old.get("date"),new.get("date")
    if a is not None and b and a!=b and new.get("phase")=="upcoming":
        generic={"coming soon","to be announced","tba","近日登場","未定",""}
        if not (a.lower() in generic and b.lower() in generic):
            out.append(("date","発売日決定" if a.lower() in generic else "発売日変更",a+" → "+b))
    if old.get("ja") is False and new.get("ja") is True:
        out.append(("ja","日本語対応追加","日本語対応が追加されました"))
    pair=(old.get("phase"),new.get("phase"))
    labels={("upcoming","early"):"早期アクセス開始",("upcoming","released"):"正式発売",("early","released"):"Ver.1.0 正式リリース"}
    if pair in labels: out.append(("release",labels[pair],labels[pair]))
    return out

def media(d):
    # Steam creates the microtrailer from the first visible trailer.
    from urllib.parse import urlsplit, urlunsplit
    def valid(v):
        return isinstance(v,str) and v.startswith("https://") and urlsplit(v).hostname.endswith((".steamstatic.com",".steamusercontent.com"))
    def available(v):
        global LAST
        if time.monotonic()+12>DEADLINE: return False
        time.sleep(max(0,LAST+1-time.monotonic()))
        try:
            with urlopen(Request(v,method="HEAD",headers={"User-Agent":"steam-rss-v2"}),timeout=8) as r:
                return r.status==200 and r.headers.get("Content-Type","").startswith("video/")
        except Exception:
            return False
        finally: LAST=time.monotonic()
    movies=d.get("movies") or []
    if not movies: return d.get("header_image",""),""
    m=movies[0]
    poster=m.get("thumbnail") or d.get("header_image","")
    candidates=[]
    for key,v in m.items():
        if key.startswith("microtrailer"):
            candidates.extend(v.values() if isinstance(v,dict) else [v])
    for v in sorted((v for v in candidates if valid(v)),key=lambda v: not urlsplit(v).path.endswith(".mp4")):
        if available(v): return poster,v
    # Derive candidate sibling assets only from Steam-provided media URLs,
    # and verify the content type before publishing.
    for key,v in m.items():
        if not key.startswith(("mp4","webm","hls","dash")): continue
        for src in (v.values() if isinstance(v,dict) else [v]):
            if not valid(src): continue
            p=urlsplit(src)
            if not p.path.endswith((".mp4",".webm",".m3u8",".mpd")): continue
            base=p.path.rsplit("/",1)[0]
            for parent in dict.fromkeys([base,base.rsplit("/",1)[0]]):
                for ext in ("mp4","webm"):
                    candidate=urlunsplit((p.scheme,p.netloc,parent+"/microtrailer."+ext,p.query,""))
                    if candidate not in candidates:
                        candidates.append(candidate)
                        if available(candidate): return poster,candidate
            # Bound extra probes per game.
            return poster,""
    return poster,""

def video_type(url):
    p=url.split("?",1)[0].lower()
    if p.endswith(".m3u8"): return "application/vnd.apple.mpegurl"
    if p.endswith(".mpd"): return "application/dash+xml"
    if p.endswith(".webm"): return "video/webm"
    if p.endswith(".mp4"): return "video/mp4"
    return "application/octet-stream"

def add(s,k,a,d,label,desc,stamp,identity,link=None):
    im,v=media(d)
    row={"title":"【"+label+"】"+d.get("name",a),"link":link or "https://store.steampowered.com/app/"+a+"/","desc":desc,"image":im,"video":v,"stamp":stamp,"guid":hashlib.sha256(identity.encode()).hexdigest()}
    for key in [k]:
        rows=s["feeds"].setdefault(key,[])
        if not any(x["guid"]==row["guid"] for x in rows): rows.insert(0,row)
        del rows[200:]

def rss(k,rows):
    ET.register_namespace("media","http://search.yahoo.com/mrss/")
    ET.register_namespace("content","http://purl.org/rss/1.0/modules/content/")
    root=ET.Element("rss",version="2.0")
    ch=ET.SubElement(root,"channel")
    for tag,val in [("title",FEED_TITLES[k]),("link","https://github.com/himat-game/steam-rss-v2"),("description",FEEDS[k]),("language","ja")]: ET.SubElement(ch,tag).text=val
    for x in rows:
        it=ET.SubElement(ch,"item")
        for tag,val in [("title",x["title"]),("link",x["link"]),("description",x["desc"]),("pubDate",email.utils.formatdate(x["stamp"],usegmt=True))]: ET.SubElement(it,tag).text=re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]","",val)
        ET.SubElement(it,"guid",isPermaLink="false").text=x["guid"]
        im=html.escape(x["image"],quote=True); v=html.escape(x["video"],quote=True)
        body=""
        if im:
            ET.SubElement(it,"{http://search.yahoo.com/mrss/}thumbnail",url=x["image"])
            body='<p><a href="'+(v or html.escape(x["link"],quote=True))+'"><img src="'+im+'"/></a></p>'
        if v:
            mime=video_type(x["video"])
            ET.SubElement(it,"{http://search.yahoo.com/mrss/}content",url=x["video"],type=mime,medium="video")
            if mime in ("video/mp4","video/webm"):
                body='<video controls loop muted playsinline preload="none" poster="'+im+'" src="'+v+'"></video><p><a href="'+v+'">公式トレーラーを再生</a></p>'+body
            else:
                store=html.escape(x["link"],quote=True)
                body='<p><a href="'+store+'"><img src="'+im+'"/></a></p>' if im else ""
                body+='<p><a href="'+store+'">Steamで公式トレーラーを再生</a></p>'
                body+='<p><a href="'+v+'">動画ストリーム（対応プレーヤー用）</a></p>'
        ET.SubElement(it,"{http://purl.org/rss/1.0/modules/content/}encoded").text=body+"<p>"+html.escape(x["desc"])+"</p>"
    ET.indent(root)
    return ET.tostring(root,encoding="utf-8",xml_declaration=True)

def main():
    global DEADLINE
    DEADLINE=time.monotonic()+210
    now=int(time.time())
    s=json.loads(STATE.read_text()) if STATE.exists() else {"known":{},"queue":{},"snapshots":{},"feeds":{},"watermark":0,"news_seen":{}}
    initial=not s["watermark"]
    apps=app_list(max(0,s["watermark"]-900) if not initial else 0)
    for a,m in apps.items():
        old=s["known"].get(a)
        if old is None:
            s["known"][a]=m
            s["queue"][a]={"new":not initial,"tries":0,"due":0}
        elif m>old:
            s["known"][a]=m
            s["queue"].setdefault(a,{"new":False,"tries":0,"due":0})
    s["watermark"]=now
    due=[a for a,q in s["queue"].items() if q["due"]<=now]
    due.sort(key=lambda a:(not s["queue"][a]["new"],-s["known"][a],int(a)))
    for a in due[:70]:
        q=s["queue"][a]
        try:
            d=get(DETAIL,{"appids":a,"cc":"jp","l":"english"}).get(a,{})
            if not d.get("success") or not d.get("data"): raise RuntimeError("not available")
            d=d["data"]
            if d.get("type")!="game":
                del s["queue"][a]; continue
            new=snapshot(d); old=s["snapshots"].get(a)
            if q["new"]:
                add(s,"new",a,d,"新規公開",d.get("short_description",""),now,"new:"+a)
            events=changes(old,new)
            if events:
                label="・".join(e[1] for e in events)
                desc=" / ".join(e[2] for e in events)
                add(s,"updates",a,d,label,desc,now,a+":updates:"+str(now)+desc)
            s["snapshots"][a]={**(old or {}),**{k:v for k,v in new.items() if v is not None}}
            del s["queue"][a]
        except Deferred: break
        except Exception:
            q["tries"]+=1
            q["due"]=now+min(86400,300*2**min(8,q["tries"]))
    # Keep only the two active feeds; preserve existing combined history.
    s["feeds"]={k:s["feeds"].get(k,[]) for k in FEEDS}
    s.pop("news_seen",None)
    ROOT.mkdir(exist_ok=True)
    for k,f in FEEDS.items(): (ROOT/(f+".xml")).write_bytes(rss(k,s["feeds"].get(k,[])))
    temp=STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(s,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    temp.replace(STATE)
    print("known",len(s["known"]),"pending",len(s["queue"]),"snapshots",len(s["snapshots"]))

if __name__=="__main__": main()
