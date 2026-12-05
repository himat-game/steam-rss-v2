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
SLOW_UNTIL = 0
LIMITS = {"new": 1000, "updates": 500}
NEW_LIMIT = 500
RETRY_LIMIT = 100
UPDATE_LIMIT = 400
RUN_SECONDS = 900
class Deferred(Exception): pass
class RateLimited(Deferred): pass

def get(url, params):
    global LAST, SLOW_UNTIL
    for attempt in range(3):
        gap = 0.8 if time.monotonic() < SLOW_UNTIL else 0.3
        wait = max(0, LAST + gap - time.monotonic())
        if time.monotonic() + wait + 20 > DEADLINE: raise Deferred()
        time.sleep(wait)
        try:
            with urlopen(Request(url+"?"+urlencode(params),headers={"User-Agent":"steam-rss-v2"}),timeout=15) as r:
                return json.load(r)
        except Exception as e:
            code = getattr(e,"code",None)
            if code == 429:
                SLOW_UNTIL = time.monotonic()+180
                # Stop this run rather than repeatedly hitting a rate limit.
                raise RateLimited() from None
            if attempt == 2 or (code is not None and code not in (500,502,503,504)):
                raise RuntimeError("Steam request failed: "+type(e).__name__) from None
            delay = 2**attempt
            if time.monotonic()+delay+20>DEADLINE: raise Deferred()
            time.sleep(delay)
        finally: LAST=time.monotonic()

def app_list(since=0):
    # Full inventory each run: newly public AppIDs can be missed by a timestamp-only query.
    p={"key":os.environ["STEAM_WEB_API_KEY"],"include_games":"true","include_dlc":"false","include_software":"false","include_videos":"false","include_hardware":"false","max_results":50000}
    if since: p["if_modified_since"]=since
    rows={}; cursor=0
    while True:
        r=get(API,{**p,"last_appid":cursor})["response"]
        for a in r.get("apps",[]): rows[str(a["appid"])]=int(a.get("last_modified",0))
        if not r.get("have_more_results"):
            if not rows and not since: raise RuntimeError("empty full app list")
            return rows
        nxt=int(r["last_appid"])
        if nxt<=cursor: raise RuntimeError("invalid pagination")
        cursor=nxt

def detail(a):
    # Keep the language constant to avoid false release-date changes.
    for cc in ("jp","us","de","gb"):
        node=get(DETAIL,{"appids":a,"cc":cc,"l":"english"}).get(a,{})
        if node.get("success") and node.get("data"):
            return node["data"]
    raise RuntimeError("store details unavailable")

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
    screenshots=d.get("screenshots") or []
    if screenshots:
        first=screenshots[0]
        image=first.get("path_full") or first.get("path_thumbnail")
        if image: return image,""
    movies=d.get("movies") or []
    if movies and movies[0].get("thumbnail"):
        return movies[0]["thumbnail"],""
    return d.get("header_image",""),""

def add(s,k,a,d,label,desc,stamp,identity,link=None):
    im,v=media(d)
    row={"title":"【"+label+"】"+d.get("name",a),"link":link or "https://store.steampowered.com/app/"+a+"/","desc":desc,"image":im,"video":v,"stamp":stamp,"guid":hashlib.sha256(identity.encode()).hexdigest()}
    for key in [k]:
        rows=s["feeds"].setdefault(key,[])
        if not any(x["guid"]==row["guid"] for x in rows): rows.insert(0,row)
        del rows[LIMITS[k]:]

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
        im=html.escape(x.get("image") or "",quote=True)
        body=""
        if im:
            ET.SubElement(it,"{http://search.yahoo.com/mrss/}thumbnail",url=x["image"])
            ET.SubElement(it,"{http://search.yahoo.com/mrss/}content",url=x["image"],medium="image")
            body='<p><a href="'+html.escape(x["link"],quote=True)+'"><img src="'+im+'"/></a></p>'
        ET.SubElement(it,"{http://purl.org/rss/1.0/modules/content/}encoded").text=body+"<p>"+html.escape(x["desc"])+"</p>"
    ET.indent(root)
    return ET.tostring(root,encoding="utf-8",xml_declaration=True)

def reconcile(s,apps,now):
    initial=not s["watermark"]
    known=s["known"]; queue=s["queue"]
    for a,m in apps.items():
        old=known.get(a)
        if old is None:
            known[a]=m
            queue[a]={"new":not initial,"tries":0,"due":0,"first":now,"changed":False}
        elif m>old:
            known[a]=m
            q=queue.setdefault(a,{"new":False,"tries":0,"due":0,"first":now})
            q["changed"]=True
    # Existing v2 state is migrated in place; never reset the known set or GUIDs.
    s["watermark"]=now
    return initial

def partitions(s,now):
    # New arrivals and retries have independent budgets. Oldest first prevents starvation.
    new=[]; retry=[]; updates=[]
    for a,q in s["queue"].items():
        if q["due"]>now: continue
        if q["new"]:
            (retry if q["tries"] else new).append(a)
        else: updates.append(a)
    key=lambda a:(s["queue"][a].get("first",s["known"].get(a,0)),int(a))
    new.sort(key=key); retry.sort(key=key)
    # Prefer changed, already baselined games; then new baselines.
    updates.sort(key=lambda a:(not (a in s["snapshots"]),not s["queue"][a].get("changed",False),-s["known"].get(a,0),int(a)))
    return new,retry,updates

def rotate(s,apps,now,limit=100):
    # Recheck a small rotating slice of already baselined games even without a modified flag.
    ids=sorted((a for a in s["snapshots"] if a in apps),key=int)
    if not ids: return
    start=int(s.get("review_cursor",0))%len(ids)
    for i in range(min(limit,len(ids))):
        a=ids[(start+i)%len(ids)]
        s["queue"].setdefault(a,{"new":False,"tries":0,"due":0,"first":now,"changed":False})
    s["review_cursor"]=(start+min(limit,len(ids)))%len(ids)

def process(s,a,now,stats):
    q=s["queue"][a]
    stats["attempted"]+=1
    try:
        d=detail(a)
        if d.get("type")!="game":
            del s["queue"][a]
            stats["non_game"]+=1
            return
        new=snapshot(d); old=s["snapshots"].get(a)
        if q["new"]:
            add(s,"new",a,d,"新規公開",d.get("short_description") or "",now,"new:"+a)
            stats["published"]+=1
        events=changes(old,new)
        if events:
            label="・".join(e[1] for e in events)
            desc=" / ".join(e[2] for e in events)
            add(s,"updates",a,d,label,desc,now,a+":updates:"+str(now)+desc)
            stats["updates"]+=1
        s["snapshots"][a]={**(old or {}),**{k:v for k,v in new.items() if v is not None}}
        del s["queue"][a]
        stats["success"]+=1
    except Deferred:
        raise
    except Exception:
        q["tries"]+=1
        q["due"]=now+min(86400,300*2**min(8,q["tries"]))
        stats["failed"]+=1

def main():
    global DEADLINE
    end=time.monotonic()+RUN_SECONDS
    DEADLINE=end
    now=int(time.time())
    s=json.loads(STATE.read_text()) if STATE.exists() else {"known":{},"queue":{},"snapshots":{},"feeds":{},"watermark":0}
    apps=app_list()
    initial=reconcile(s,apps,now)
    rotate(s,apps,now)
    new,retry,updates=partitions(s,now)
    stats={"attempted":0,"published":0,"updates":0,"success":0,"failed":0,"non_game":0}
    print("inventory",len(apps),"initial",initial,"due_new",len(new),"due_retry",len(retry),"due_updates",len(updates))
    # Reserve time for retries and update detection, but allow unused time to roll forward.
    phases=[("new",new[:NEW_LIMIT],end-240),("retry",retry[:RETRY_LIMIT],end-150),("updates",updates[:UPDATE_LIMIT],end)]
    stopped=False
    for name,ids,deadline in phases:
        if stopped: break
        DEADLINE=deadline
        before=stats.copy()
        for a in ids:
            if time.monotonic()+20>DEADLINE: break
            try: process(s,a,now,stats)
            except RateLimited:
                print("rate limited; saving progress for next run")
                stopped=True
                break
            except Deferred: break
        print("phase",name,json.dumps({k:stats[k]-before[k] for k in stats}))
    s["feeds"]={k:s["feeds"].get(k,[])[:LIMITS[k]] for k in FEEDS}
    s.pop("news_seen",None)
    ROOT.mkdir(exist_ok=True)
    # Validate before writing either feed or state.
    output={k:rss(k,s["feeds"][k]) for k in FEEDS}
    for data in output.values(): ET.fromstring(data)
    for k,f in FEEDS.items():
        (ROOT/(f+".xml")).write_bytes(output[k])
    temp=STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(s,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    temp.replace(STATE)
    print("known",len(s["known"]),"pending",len(s["queue"]),"snapshots",len(s["snapshots"]))
    print("result",json.dumps(stats),"pending_new",sum(q["new"] for q in s["queue"].values()))

if __name__=="__main__": main()
