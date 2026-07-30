"""
ClipForge Pro — Enhanced Backend
pip install flask anthropic faster-whisper python-dotenv imageio-ffmpeg
"""
import os,json,subprocess,base64,re,struct,uuid,tempfile,shutil,threading,time
from pathlib import Path
from flask import Flask,request,jsonify,send_file,render_template,Response

app=Flask(__name__)
app.config["MAX_CONTENT_LENGTH"]=4*1024*1024*1024

UPLOAD_DIR=Path("uploads"); UPLOAD_DIR.mkdir(exist_ok=True)
VIDEOS={}; EXPORTS={}

# ─── API KEY ───────────────────────────────────────────────
_RUNTIME_KEY=""; _anthropic_client=None; _client_key_used=""
CONFIG_FILE=Path(__file__).parent/"clipforge_config.txt"

def _load_config_key():
    try:
        if CONFIG_FILE.exists():
            for line in CONFIG_FILE.read_text().splitlines():
                if line.startswith("ANTHROPIC_API_KEY="):
                    return line.split("=",1)[1].strip()
    except: pass
    return ""

def _save_config_key(key):
    try:
        lines=[l for l in (CONFIG_FILE.read_text().splitlines() if CONFIG_FILE.exists() else []) if not l.startswith("ANTHROPIC_API_KEY=")]
        lines.append(f"ANTHROPIC_API_KEY={key}")
        CONFIG_FILE.write_text("\n".join(lines)+"\n")
    except: pass

def get_api_key():
    return _RUNTIME_KEY or os.environ.get("ANTHROPIC_API_KEY","").strip() or _load_config_key()

_k=_load_config_key()
if _k and not os.environ.get("ANTHROPIC_API_KEY"): os.environ["ANTHROPIC_API_KEY"]=_k

def get_client():
    global _anthropic_client,_client_key_used
    import anthropic as _ant
    key=get_api_key()
    if not key: raise RuntimeError("No API key. Click ⚙ Settings to enter your Anthropic key.")
    if _anthropic_client is None or key!=_client_key_used:
        _anthropic_client=_ant.Anthropic(api_key=key); _client_key_used=key
    return _anthropic_client

# ─── FFMPEG ────────────────────────────────────────────────
_FF=None
def get_ffmpeg():
    global _FF
    if _FF: return _FF
    env=os.environ.get("FFMPEG_PATH","").strip()
    if env and os.path.isfile(env): _FF=env; return _FF
    try:
        import imageio_ffmpeg as _iio
        exe=_iio.get_ffmpeg_exe()
        if exe and os.path.isfile(exe): _FF=exe; return _FF
    except: pass
    found=shutil.which("ffmpeg")
    if found: _FF=found; return _FF
    for p in ["/usr/bin/ffmpeg","/usr/local/bin/ffmpeg","/opt/homebrew/bin/ffmpeg",r"C:\ffmpeg\bin\ffmpeg.exe"]:
        if os.path.isfile(p): _FF=p; return _FF
    raise RuntimeError("ffmpeg not found. Run: pip install imageio-ffmpeg")

def run_ff(*args,timeout=300):
    ff=get_ffmpeg()
    return subprocess.run([ff,"-y","-hide_banner","-loglevel","error"]+list(args),capture_output=True,text=True,timeout=timeout)

def probe_video(path):
    ff=get_ffmpeg()
    r=subprocess.run([ff,"-i",str(path)],capture_output=True,text=True,timeout=30)
    t=r.stderr
    dur=0.0
    m=re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)",t)
    if m: dur=int(m.group(1))*3600+int(m.group(2))*60+float(m.group(3))
    w=h=0
    vm=re.search(r"Video:.*?(\d{2,5})x(\d{2,5})",t)
    if vm: w,h=int(vm.group(1)),int(vm.group(2))
    fps=30.0
    fm=re.search(r"(\d+(?:\.\d+)?)\s*fps",t)
    if fm: fps=float(fm.group(1))
    if dur==0: raise RuntimeError(f"Cannot read video metadata:\n{t[-500:]}")
    return {"duration":round(dur,3),"width":w,"height":h,"fps":fps,"size":os.path.getsize(path),"has_audio":"Audio:" in t}

def extract_frame_b64(vid_path,t,max_width=512):
    meta=next((v for v in VIDEOS.values() if v["path"]==str(vid_path)),None)
    dur=meta["duration"] if meta else 99999
    t=max(0.0,min(float(t),dur-0.1))
    with tempfile.NamedTemporaryFile(suffix=".jpg",delete=False) as f: out=f.name
    try:
        r=run_ff("-ss",str(t),"-i",str(vid_path),"-vframes","1","-vf",f"scale={max_width}:-2","-q:v","4",out,timeout=25)
        if r.returncode!=0 or not os.path.exists(out) or os.path.getsize(out)==0:
            raise RuntimeError(f"frame failed: {r.stderr[-100:]}")
        with open(out,"rb") as fh: return base64.b64encode(fh.read()).decode()
    finally:
        try: os.unlink(out)
        except: pass

def fmt_time(t): return f"{int(t//60)}:{int(t%60):02d}"
def fmt_dur(t): return f"{t:.0f}s" if t<60 else f"{int(t//60)}m {int(t%60)}s"

def escape_dt(text):
    text=re.sub(r"[^\x00-\x7F]+","",text).strip()
    for ch,esc in [("\\","\\\\"),("'","\\'"),(":",r"\:"),("%",r"\%"),("[",r"\["),("]",r"\]")]: text=text.replace(ch,esc)
    return text or "CTA"

def find_font():
    for c in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf","/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf","/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf","/System/Library/Fonts/Helvetica.ttc","C:/Windows/Fonts/arialbd.ttf"]:
        if os.path.isfile(c): return c
    for d in ["/usr/share/fonts","/usr/local/share/fonts",os.path.expanduser("~/Library/Fonts")]:
        if os.path.isdir(d):
            for root,_,files in os.walk(d):
                for fn in files:
                    if fn.lower().endswith(".ttf"): return os.path.join(root,fn)
    return None

FONT=find_font()
PDIMS={"ig-reels":(1080,1920),"ig-post":(1080,1080),"ig-story":(1080,1920),"yt":(1920,1080),"yt-shorts":(1080,1920),"tiktok":(1080,1920)}

# ─── ROUTES ────────────────────────────────────────────────

@app.route("/")
def index(): return render_template("index.html")

@app.route("/set_key",methods=["POST"])
def set_key():
    global _RUNTIME_KEY,_anthropic_client,_client_key_used
    key=(request.json or {}).get("key","").strip()
    if not key: return jsonify({"error":"Key is empty"}),400
    if not key.startswith("sk-"): return jsonify({"error":"Key should start with sk-"}),400
    _RUNTIME_KEY=key; _anthropic_client=None; _client_key_used=""
    _save_config_key(key)
    return jsonify({"ok":True,"saved_to_file":CONFIG_FILE.exists()})

@app.route("/get_key_status")
def get_key_status():
    key=get_api_key()
    return jsonify({"set":bool(key),"preview":f"...{key[-6:]}" if key else None,
                    "source":"runtime" if _RUNTIME_KEY else "env" if os.environ.get("ANTHROPIC_API_KEY") else "file" if _load_config_key() else "none"})

@app.route("/status")
def status():
    try: ff=get_ffmpeg(); ff_ok=True; ff_err=None
    except RuntimeError as e: ff=None; ff_ok=False; ff_err=str(e)
    return jsonify({"ffmpeg":ff,"ffmpeg_ok":ff_ok,"ffmpeg_error":ff_err,"font":FONT,"api_key":bool(get_api_key())})

@app.route("/upload",methods=["POST"])
def upload():
    try: get_ffmpeg()
    except RuntimeError as e: return jsonify({"error":str(e)}),500
    if "video" not in request.files: return jsonify({"error":"No file (field: video)"}),400
    f=request.files["video"]
    vid_id=str(uuid.uuid4()); ext=Path(f.filename).suffix.lower() or ".mp4"
    path=UPLOAD_DIR/f"{vid_id}{ext}"
    try: f.save(str(path))
    except Exception as e: return jsonify({"error":str(e)}),500
    try: meta=probe_video(path)
    except Exception as e: path.unlink(missing_ok=True); return jsonify({"error":str(e)}),500
    VIDEOS[vid_id]={**meta,"path":str(path),"filename":f.filename}
    return jsonify({"id":vid_id,**meta})

@app.route("/video/<vid_id>")
def serve_video(vid_id):
    if vid_id not in VIDEOS: return "Not found",404
    path=VIDEOS[vid_id]["path"]
    if not os.path.exists(path): return "Missing",404
    fs=os.path.getsize(path)
    rh=request.headers.get("Range","")
    m=re.search(r"bytes=(\d+)-(\d*)",rh)
    if m:
        s=int(m.group(1)); e=int(m.group(2)) if m.group(2) else min(s+2*1024*1024-1,fs-1); ln=e-s+1
        def _s():
            with open(path,"rb") as fh:
                fh.seek(s); rem=ln
                while rem>0:
                    ch=fh.read(min(65536,rem))
                    if not ch: break
                    rem-=len(ch); yield ch
        return Response(_s(),206,headers={"Content-Range":f"bytes {s}-{e}/{fs}","Accept-Ranges":"bytes","Content-Length":str(ln),"Content-Type":"video/mp4"})
    return send_file(path,mimetype="video/mp4",conditional=True)

@app.route("/frame")
def get_frame():
    vid_id=request.args.get("id","")
    if vid_id not in VIDEOS: return "Not found",404
    t=float(request.args.get("t",0)); w=int(request.args.get("w",512))
    try: data=extract_frame_b64(VIDEOS[vid_id]["path"],t,w)
    except Exception as e: return str(e),500
    tmp=tempfile.NamedTemporaryFile(suffix=".jpg",delete=False)
    tmp.write(base64.b64decode(data)); tmp.close()
    return send_file(tmp.name,mimetype="image/jpeg")

@app.route("/waveform",methods=["POST"])
def waveform():
    vid_id=(request.json or {}).get("id","")
    if vid_id not in VIDEOS: return jsonify({"peaks":[0.3]*120})
    v=VIDEOS[vid_id]
    if not v.get("has_audio"): return jsonify({"peaks":[0.08+0.04*(i%7) for i in range(120)]})
    try:
        ff=get_ffmpeg(); dur=min(v["duration"],600)
        cmd=[ff,"-hide_banner","-loglevel","error","-i",v["path"],"-ac","1","-ar","4000","-t",str(dur),"-f","f32le","-vn","pipe:1"]
        r=subprocess.run(cmd,capture_output=True,timeout=45)
        raw=r.stdout
        if len(raw)<8: raise ValueError("no data")
        samp=struct.unpack(f"{len(raw)//4}f",raw[:len(raw)//4*4])
        N=120; step=max(1,len(samp)//N)
        peaks=[round(min(1.0,max((abs(s) for s in samp[i*step:(i+1)*step]),default=0)*2.5),3) for i in range(N)]
        return jsonify({"peaks":peaks})
    except:
        import random; random.seed(42)
        return jsonify({"peaks":[round(0.1+random.random()*0.8,3) for _ in range(120)]})

@app.route("/analyze",methods=["POST"])
def analyze():
    data=request.json or {}; vid_id=data.get("id","")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    v=VIDEOS[vid_id]; dur=v["duration"]; platform=data.get("platform","ig-reels")
    plat_label={"ig-reels":"Instagram Reels (9:16,90s)","ig-post":"Instagram Post (1:1,60s)","ig-story":"IG Story (9:16,15s)","yt":"YouTube (16:9)","yt-shorts":"YT Shorts (9:16,60s)","tiktok":"TikTok (9:16,10min)"}.get(platform,platform)
    n=4 if dur<60 else 5 if dur<300 else 6 if dur<900 else 8
    frames=[]
    for i in range(n):
        frac=0.02+0.96*i/max(n-1,1)
        try:
            img=extract_frame_b64(v["path"],dur*frac,max_width=420)
            if img: t=dur*frac; frames.append({"t":round(t,2),"ts":fmt_time(t),"data":img})
        except: pass
    if not frames: return jsonify({"error":"Could not extract frames"}),500
    content=[]
    for i,fr in enumerate(frames):
        content.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":fr["data"]}})
        content.append({"type":"text","text":f"Frame {i+1}/{len(frames)} at {fr['ts']} (t={fr['t']}s)"})
    content.append({"type":"text","text":f"""
You are a viral social media content strategist. Video: {fmt_dur(dur)} ({dur:.1f}s). Target: {plat_label}. Timestamps MUST be 0-{dur:.1f}s.
Return ONLY compact valid JSON (no markdown):
{{"overview":"2-sentence summary","mood":"energetic|calm|educational|entertaining|emotional","contentType":"talking-head|tutorial|vlog|interview|product|event","recommendedPlatform":"ig-reels|yt-shorts|tiktok|yt|ig-post","engagementPrediction":"high|medium|low","hookStrength":8,"segments":[{{"label":"Hook","startTime":0.0,"endTime":15.0,"score":9,"why":"1 sentence","description":"visual description","dialogue":"inferred speech","suggestedCTA":"Subscribe!","hookScore":8,"subjectPos":{{"x":0.5,"y":0.4}},"subjectDesc":"main subject"}}],"storyArc":{{"hook":"first 3s","problem":"tension","resolution":"payoff"}},"transcript":[{{"time":0.0,"text":"scene + dialogue"}}],"thumbnailMoments":[{{"time":0.0,"reason":"why this frame grabs attention"}}]}}
Provide 3 segments, 3 thumbnail moments, 6-8 transcript entries.
"""})
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=3000,messages=[{"role":"user","content":content}])
        raw=resp.content[0].text
        m=re.search(r"\{.*\}",raw,re.DOTALL)
        if not m: return jsonify({"error":"No JSON","raw":raw[:400]}),500
        result=json.loads(m.group())
    except (json.JSONDecodeError,Exception) as e: return jsonify({"error":str(e)}),500
    for seg in result.get("segments",[]):
        seg["startTime"]=max(0.0,min(dur*0.97,float(seg.get("startTime",0))))
        seg["endTime"]=min(dur,max(seg["startTime"]+0.5,float(seg.get("endTime",seg["startTime"]+10))))
    for tr in result.get("transcript",[]): tr["time"]=max(0.0,min(dur,float(tr.get("time",0))))
    for tm in result.get("thumbnailMoments",[]): tm["time"]=max(0.0,min(dur,float(tm.get("time",0))))
    return jsonify(result)

@app.route("/hook_score",methods=["POST"])
def hook_score():
    data=request.json or {}; vid_id=data.get("id",""); t=float(data.get("startTime",0))
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    try:
        img=extract_frame_b64(VIDEOS[vid_id]["path"],t,480)
        img2=extract_frame_b64(VIDEOS[vid_id]["path"],t+2,480)
    except Exception as e: return jsonify({"error":str(e)}),500
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=400,messages=[{"role":"user","content":[
            {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}},
            {"type":"text","text":"Frame 1 (clip start)"},
            {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img2}},
            {"type":"text","text":"Frame 2 (2s later). Rate hook strength for social media. Return ONLY JSON: {\"score\":8,\"rating\":\"Strong|Good|Weak\",\"reason\":\"1-sentence reason\",\"improvement\":\"1-sentence tip\"}"}
        ]}])
        raw=resp.content[0].text; m=re.search(r"\{.*\}",raw,re.DOTALL)
        return jsonify(json.loads(m.group()) if m else {"score":5,"rating":"Unknown","reason":"Could not analyze","improvement":""})
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/build_narrative",methods=["POST"])
def build_narrative():
    data=request.json or {}; vid_id=data.get("id",""); clips=data.get("clips",[]); platform=data.get("platform","ig-reels"); goal=data.get("goal","drive engagement")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    if not clips: return jsonify({"error":"No clips"}),400
    pname={"ig-reels":"Instagram Reels","ig-post":"Instagram Post","ig-story":"IG Story","yt":"YouTube","yt-shorts":"YouTube Shorts","tiktok":"TikTok"}.get(platform,platform)
    content=[]
    for i,clip in enumerate(clips[:6]):
        try:
            mid=(float(clip.get("in",0))+float(clip.get("out",0)))/2
            img=extract_frame_b64(VIDEOS[vid_id]["path"],mid,360)
            if img:
                content.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}})
                content.append({"type":"text","text":f"Clip {i+1}: {fmt_time(clip.get('in',0))}-{fmt_time(clip.get('out',0))} ({float(clip.get('out',0))-float(clip.get('in',0)):.1f}s)"})
        except: pass
    total=sum(float(c.get("out",0))-float(c.get("in",0)) for c in clips)
    content.append({"type":"text","text":f"""
{len(clips)} clips, {total:.0f}s total for {pname}. Goal: {goal}.
Create a cohesive narrative. Return ONLY valid JSON:
{{"title":"Viral title","hook":"Opening 3s hook line","narrativeArc":"3-sentence story arc","clipDirections":[{{"clipIndex":0,"direction":"What to emphasize","cta":"CTA text or empty","ctaPosition":"top|center|bottom","transition":"cut|fade"}}],"closingCTA":"Final CTA","captionHook":"First caption line","hashtags":["tag1","tag2","tag3","tag4","tag5"],"postingTip":"Single most important tip for {pname}"}}
"""})
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=1500,messages=[{"role":"user","content":content}])
        raw=resp.content[0].text; m=re.search(r"\{.*\}",raw,re.DOTALL)
        if not m: return jsonify({"error":"No JSON"}),500
        return jsonify(json.loads(m.group()))
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/thumbnail_picks",methods=["POST"])
def thumbnail_picks():
    data=request.json or {}; vid_id=data.get("id",""); start=float(data.get("start",0)); end=float(data.get("end",10))
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    dur=end-start; candidates=[]; times=[]
    for i in range(5):
        t=start+dur*(0.1+0.8*i/4)
        try:
            img=extract_frame_b64(VIDEOS[vid_id]["path"],t,480)
            if img: candidates.append(img); times.append(round(t,2))
        except: pass
    if not candidates: return jsonify({"error":"No frames"}),500
    content=[]
    for i,(img,t) in enumerate(zip(candidates,times)):
        content.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}})
        content.append({"type":"text","text":f"Frame {i+1} at t={fmt_time(t)}"})
    content.append({"type":"text","text":"Score as social media thumbnails. Return ONLY JSON:\n{\"picks\":[{\"frameIndex\":0,\"time\":0.0,\"score\":8,\"reason\":\"Why this works\",\"textOverlaySuggestion\":\"Bold text to add\"}]}\nRank best first."})
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=600,messages=[{"role":"user","content":content}])
        raw=resp.content[0].text; m=re.search(r"\{.*\}",raw,re.DOTALL)
        if not m: return jsonify({"error":"No JSON"}),500
        result=json.loads(m.group())
        for pick in result.get("picks",[]):
            idx=pick.get("frameIndex",0)
            if 0<=idx<len(times): pick["time"]=times[idx]; pick["frameB64"]=candidates[idx]
        return jsonify(result)
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/transcribe",methods=["POST"])
def transcribe():
    data=request.json or {}; vid_id=data.get("id","")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    v=VIDEOS[vid_id]
    if not v.get("has_audio"): return jsonify({"error":"No audio"}),400
    audio=str(UPLOAD_DIR/f"{vid_id}_audio.wav")
    try:
        r=run_ff("-i",v["path"],"-ac","1","-ar","16000","-vn",audio,timeout=180)
        if r.returncode!=0: return jsonify({"error":f"Audio extract failed: {r.stderr[-200:]}"}),500
    except Exception as e: return jsonify({"error":str(e)}),500
    try:
        try:
            from faster_whisper import WhisperModel
            model=WhisperModel("base",device="cpu",compute_type="int8")
            sg,info=model.transcribe(audio,beam_size=5,word_timestamps=True,vad_filter=True)
            segs=[{"start":round(s.start,2),"end":round(s.end,2),"text":s.text.strip(),"words":[{"word":w.word.strip(),"start":round(w.start,2),"end":round(w.end,2)} for w in (s.words or [])]} for s in sg]
            return jsonify({"segments":segs,"language":info.language,"source":"faster-whisper"})
        except ImportError:
            import whisper; model=whisper.load_model("base")
            result=model.transcribe(audio,word_timestamps=True)
            segs=[{"start":round(s["start"],2),"end":round(s["end"],2),"text":s["text"].strip(),"words":s.get("words",[])} for s in result.get("segments",[])]
            return jsonify({"segments":segs,"language":result.get("language","?"),"source":"openai-whisper"})
    except ImportError: return jsonify({"error":"Run: pip install faster-whisper"}),500
    except Exception as e: return jsonify({"error":str(e)}),500
    finally:
        try: os.unlink(audio)
        except: pass

@app.route("/detect",methods=["POST"])
def detect():
    data=request.json or {}; vid_id=data.get("id",""); t=float(data.get("timestamp",0))
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    try: img=extract_frame_b64(VIDEOS[vid_id]["path"],t,640)
    except Exception as e: return jsonify({"error":str(e)}),500
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=500,messages=[{"role":"user","content":[
            {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}},
            {"type":"text","text":'Detect subjects in this frame. Return ONLY JSON:\n{"subjects":[{"label":"Person 1","x":0.5,"y":0.35,"prominence":"primary","desc":"brief"}],"strategy":"Crop recommendation","frameContext":"Scene description"}'}
        ]}])
        raw=resp.content[0].text; m=re.search(r"\{.*\}",raw,re.DOTALL)
        if not m: return jsonify({"error":"No JSON"}),500
        result=json.loads(m.group()); result["frameImage"]=f"data:image/jpeg;base64,{img}"
        return jsonify(result)
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/generate_content",methods=["POST"])
def generate_content():
    data=request.json or {}; vid_id=data.get("id","")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    t=float(data.get("timestamp",0)); platform=data.get("platform","ig-reels"); clip_dur=float(data.get("clipDuration",15))
    try: img=extract_frame_b64(VIDEOS[vid_id]["path"],t,512)
    except Exception as e: return jsonify({"error":str(e)}),500
    pname={"ig-reels":"Instagram Reels","ig-post":"Instagram Post","ig-story":"IG Story","yt":"YouTube","yt-shorts":"YouTube Shorts","tiktok":"TikTok"}.get(platform,platform)
    try:
        import anthropic as _ant; client=get_client()
        resp=client.messages.create(model="claude-sonnet-4-20250514",max_tokens=900,messages=[{"role":"user","content":[
            {"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}},
            {"type":"text","text":f'Create viral content for {pname} ({clip_dur:.0f}s). Return ONLY JSON:\n{{"title":"≤60 chars","caption":"2-3 sentences with hook+CTA","hashtags":["tag1","tag2","tag3","tag4","tag5","tag6","tag7","tag8","tag9","tag10"],"tips":"2-3 tips","bestPostingTime":"Best posting time","audioSuggestion":"Trending audio style"}}'}
        ]}])
        raw=resp.content[0].text; m=re.search(r"\{.*\}",raw,re.DOTALL)
        if not m: return jsonify({"error":"No JSON"}),500
        return jsonify(json.loads(m.group()))
    except Exception as e: return jsonify({"error":str(e)}),500

def build_clip_vf(clip,out_w,out_h,all_ctas,add_captions,caption_segs):
    """Build ffmpeg -vf filter string for one clip."""
    src_w=clip.get("src_w",out_w); src_h=clip.get("src_h",out_h)
    off_x=float(clip.get("cropOffsetX",0)); off_y=float(clip.get("cropOffsetY",0))
    ta=out_w/out_h; sa=src_w/src_h if src_h else 1
    if sa>ta: ch=src_h; cw=int(round(ch*ta)); ax=(src_w-cw)/2; ay=0.0
    else: cw=src_w; ch=int(round(cw/ta)); ax=0.0; ay=(src_h-ch)/2
    cx=int(round(max(0,min(src_w-cw,ax+off_x)))); cy=int(round(max(0,min(src_h-ch,ay+off_y))))
    vf=[f"crop={cw}:{ch}:{cx}:{cy}",f"scale={out_w}:{out_h}","fps=30","setsar=1"]
    fa=f":fontfile='{FONT}'" if FONT else ""
    clip_dur=float(clip.get("out",10))-float(clip.get("in",0))
    ctas=list(clip.get("ctas",[])) + [c for c in all_ctas if c.get("clipIndex",-1)==-1]
    for cta in ctas:
        s=float(cta.get("s",0)); e=float(cta.get("e",3))
        rel_s=max(0.0,s); rel_e=min(clip_dur,e)
        if rel_s>=clip_dur: continue
        text=escape_dt(cta.get("text",""))
        if not text: continue
        pos=cta.get("pos","bottom"); style=cta.get("style","pill")
        raw_c=cta.get("color","#f97316").lstrip("#"); hex_c=f"0x{raw_c.upper()}" if len(raw_c)==6 else "0xF97316"
        fsize=int(out_h*0.055)
        y_ex={"top":"h*0.08","center":"(h-text_h)/2","bottom":"h*0.88"}.get(pos,"h*0.88")
        en=f"enable='between(t,{rel_s:.3f},{rel_e:.3f})'"
        if style in("pill","pop"): vf.append(f"drawtext=text='{text}'{fa}:fontsize={fsize}:fontcolor=white:x=(w-text_w)/2:y={y_ex}:box=1:boxcolor={hex_c}@0.92:boxborderw={fsize//3}:{en}")
        elif style=="banner": vf.append(f"drawtext=text='{text}'{fa}:fontsize={fsize}:fontcolor=white:x=(w-text_w)/2:y={y_ex}:box=1:boxcolor=0x000000@0.82:boxborderw={int(fsize*0.55)}:boxwidth=w:{en}")
        else: vf.append(f"drawtext=text='{text}'{fa}:fontsize={fsize}:fontcolor=white:x=(w-text_w)/2:y={y_ex}:borderw=3:bordercolor=0x000000:{en}")
    if add_captions:
        fc=int(out_h*0.048)
        clip_start=float(clip.get("in",0))
        for seg in caption_segs:
            rel_s=float(seg.get("start",0))-clip_start; rel_e=float(seg.get("end",0))-clip_start
            if rel_e<=0 or rel_s>=clip_dur: continue
            cap=escape_dt(seg.get("text",""))
            if not cap: continue
            en=f"enable='between(t,{max(0,rel_s):.3f},{min(clip_dur,rel_e):.3f})'"
            vf.append(f"drawtext=text='{cap}'{fa}:fontsize={fc}:fontcolor=white:x=(w-text_w)/2:y=h*0.82:box=1:boxcolor=0x000000@0.7:boxborderw={fc//4}:{en}")
    return ",".join(vf)

@app.route("/stitch",methods=["POST"])
def stitch():
    data=request.json or {}; clips=data.get("clips",[]); platform=data.get("platform","ig-reels")
    add_captions=data.get("addCaptions",False); caption_segs=data.get("captionSegments",[]); all_ctas=data.get("ctas",[])
    transition=data.get("transition","cut")
    if not clips: return jsonify({"error":"No clips"}),400
    out_w,out_h=PDIMS.get(platform,(1080,1920))
    tmp_clips=[]; concat_f=tempfile.NamedTemporaryFile(mode="w",suffix=".txt",delete=False)
    try:
        for idx,clip in enumerate(clips):
            vid_id=clip.get("vidId","") or clip.get("id","")
            if vid_id not in VIDEOS: return jsonify({"error":f"Clip {idx+1}: video not found"}),404
            v=VIDEOS[vid_id]
            start=float(clip.get("in",0))
            raw_end=float(clip.get("out",v["duration"]))
            if clip.get("duration"): raw_end=start+float(clip["duration"])
            end=min(v["duration"],max(raw_end,start+0.1))
            clip["src_w"]=v["width"]; clip["src_h"]=v["height"]
            vf=build_clip_vf(clip,out_w,out_h,all_ctas,add_captions,caption_segs)
            if transition=="fade":
                dur=end-start
                vf+=f",fade=t=in:st=0:d=0.35,fade=t=out:st={max(0,dur-0.35):.3f}:d=0.35"
            out_c=str(UPLOAD_DIR/f"clip_{uuid.uuid4().hex[:8]}.mp4")
            r=run_ff("-ss",str(start),"-to",str(end),"-i",v["path"],"-vf",vf,"-c:v","libx264","-crf","22","-preset","fast","-c:a","aac","-b:a","128k","-ar","44100","-ac","2","-movflags","+faststart",out_c,timeout=600)
            if r.returncode!=0: return jsonify({"error":f"Clip {idx+1} failed:\n{r.stderr[-300:]}"}),500
            tmp_clips.append(out_c); concat_f.write(f"file '{out_c}'\n")
        concat_f.close()
        out_final=str(UPLOAD_DIR/f"stitched_{uuid.uuid4().hex[:8]}.mp4")
        r=run_ff("-f","concat","-safe","0","-i",concat_f.name,"-c","copy",out_final,timeout=300)
        if r.returncode!=0: return jsonify({"error":f"Stitch failed:\n{r.stderr[-300:]}"}),500
        export_id=str(uuid.uuid4())
        EXPORTS[export_id]={"path":out_final,"label":f"stitched_{platform}.mp4"}
        def _del():
            time.sleep(30)
            for p in tmp_clips:
                try: os.unlink(p)
                except: pass
            try: os.unlink(concat_f.name)
            except: pass
        threading.Thread(target=_del,daemon=True).start()
        return jsonify({"exportId":export_id,"ok":True})
    except subprocess.TimeoutExpired: return jsonify({"error":"Timed out. Try shorter clips."}),500
    except Exception as e: return jsonify({"error":str(e)}),500

@app.route("/download/<export_id>")
def download(export_id):
    if export_id not in EXPORTS: return "Not found",404
    ex=EXPORTS[export_id]
    if not os.path.exists(ex["path"]): return "Expired",410
    def _del():
        time.sleep(20)
        try: os.unlink(ex["path"])
        except: pass
        EXPORTS.pop(export_id,None)
    threading.Thread(target=_del,daemon=True).start()
    return send_file(ex["path"],as_attachment=True,download_name=ex["label"],mimetype="video/mp4")

@app.route("/export",methods=["POST"])
def export_clip():
    data=request.json or {}; vid_id=data.get("id","")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    v=VIDEOS[vid_id]
    start=max(0.0,min(float(data.get("start",0)),v["duration"]-0.1))
    end=min(v["duration"],max(float(data.get("end",v["duration"])),start+0.1))
    plat=data.get("platform","ig-reels"); out_w,out_h=PDIMS.get(plat,(1080,1920))
    clip={"in":start,"out":end,"src_w":v["width"],"src_h":v["height"],
          "cropOffsetX":float(data.get("cropOffsetX",0)),"cropOffsetY":float(data.get("cropOffsetY",0)),
          "ctas":data.get("ctas",[])}
    vf=build_clip_vf(clip,out_w,out_h,[],data.get("addCaptions",False),data.get("captionSegments",[]))
    out_path=str(UPLOAD_DIR/f"export_{uuid.uuid4().hex[:8]}.mp4")
    try:
        r=run_ff("-ss",str(start),"-to",str(end),"-i",v["path"],"-vf",vf,"-c:v","libx264","-crf","22","-preset","fast","-c:a","aac","-b:a","128k","-movflags","+faststart",out_path,timeout=600)
        if r.returncode!=0: return jsonify({"error":r.stderr[-400:]}),500
    except subprocess.TimeoutExpired: return jsonify({"error":"Export timed out"}),500
    fname=f"clipforge_{plat}_{int(start)}s-{int(end)}s.mp4"
    def _c():
        time.sleep(15)
        try: os.unlink(out_path)
        except: pass
    threading.Thread(target=_c,daemon=True).start()
    return send_file(out_path,as_attachment=True,download_name=fname,mimetype="video/mp4")

if __name__=="__main__":
    key=get_api_key()
    try: ff=get_ffmpeg(); ff_s=f"✅  {ff}"
    except RuntimeError as e: ff_s=f"❌  {e}"
    print(f"\n{'═'*56}\n  ✂️   ClipForge Pro\n{'═'*56}")
    print(f"  ffmpeg  : {ff_s}")
    print(f"  font    : {'✅  '+FONT if FONT else '⚠️  none'}")
    print(f"  API key : {'✅  set' if key else '❌  NOT SET → click ⚙ Settings in the app'}")
    print(f"  URL     : http://localhost:5000\n{'═'*56}\n")
    app.run(debug=False,port=5000,threaded=True)
