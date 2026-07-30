"""ClipForge Pro — Fast two-mode generator with configurable parameters."""
import os,json,subprocess,base64,re,uuid,shutil,threading,time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed,wait,FIRST_COMPLETED
from flask import Flask,request,jsonify,send_file,render_template,Response

app=Flask(__name__)
UPLOAD_DIR=Path(__file__).parent.resolve()/"uploads"
UPLOAD_DIR.mkdir(parents=True,exist_ok=True)
VIDEOS={}; EXPORTS={}; JOBS={}; CHUNK_SESSIONS={}

# ── ffmpeg ─────────────────────────────────────────────────
_FF=None
def ffmpeg():
    global _FF
    if _FF: return _FF
    try:
        import imageio_ffmpeg as x; e=x.get_ffmpeg_exe()
        if e and os.path.isfile(e): _FF=e; return _FF
    except: pass
    f=shutil.which("ffmpeg")
    if f: _FF=f; return _FF
    for p in ["/opt/homebrew/bin/ffmpeg","/usr/local/bin/ffmpeg","/usr/bin/ffmpeg"]:
        if os.path.isfile(p): _FF=p; return _FF
    raise RuntimeError("ffmpeg not found — pip install imageio-ffmpeg")

def run_ff(*args,timeout=600):
    return subprocess.run([ffmpeg(),"-y","-hide_banner","-loglevel","error"]+list(args),
                          capture_output=True,text=True,timeout=timeout)

def ff_err(r):
    lines=[l for l in r.stderr.splitlines() if l.strip() and
           not any(l.startswith(p) for p in ("frame=","size=","speed=","bitrate=","video:","audio:"))]
    return "\n".join(lines[-6:]) if lines else r.stderr[-150:]

def probe(path):
    r=subprocess.run([ffmpeg(),"-i",str(path)],capture_output=True,text=True,timeout=30)
    t=r.stderr; dur=0.0
    m=re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)",t)
    if m: dur=int(m[1])*3600+int(m[2])*60+float(m[3])
    w=h=0
    m2=re.search(r"Video:.*?(\d{2,5})x(\d{2,5})",t)
    if m2: w,h=int(m2[1]),int(m2[2])
    fps=30.0
    m3=re.search(r"(\d+(?:\.\d+)?)\s*fps",t)
    if m3: fps=float(m3[1])
    return {"duration":round(dur,3),"width":w,"height":h,"fps":round(fps,2),"has_audio":"Audio:" in t}

def probe_dur(path):
    try:
        r=subprocess.run([ffmpeg(),"-i",path],capture_output=True,text=True,timeout=10)
        m=re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)",r.stderr)
        if m: return int(m[1])*3600+int(m[2])*60+float(m[3])
    except: pass
    return None

def frame_b64(path,t,w=400):
    UPLOAD_DIR.mkdir(parents=True,exist_ok=True)
    tmp=str(UPLOAD_DIR/f"_fr_{uuid.uuid4().hex[:8]}.jpg")
    try:
        r=run_ff("-ss",str(t),"-i",path,"-vframes","1","-vf",f"scale={w}:-2","-q:v","4",tmp,timeout=20)
        if r.returncode!=0 or not os.path.exists(tmp) or os.path.getsize(tmp)<100: return ""
        return base64.b64encode(open(tmp,"rb").read()).decode()
    finally:
        try: os.unlink(tmp)
        except: pass

# ── API key ────────────────────────────────────────────────
_RUNTIME_KEY=""; _client=None; _client_key=""
CONFIG_FILE=Path(__file__).parent/"clipforge_config.txt"

def _load_cfg():
    try:
        if CONFIG_FILE.exists():
            for l in CONFIG_FILE.read_text().splitlines():
                if l.startswith("ANTHROPIC_API_KEY="): return l.split("=",1)[1].strip()
    except: pass
    return ""

def _save_cfg(k):
    try:
        lines=[l for l in (CONFIG_FILE.read_text().splitlines() if CONFIG_FILE.exists() else [])
               if not l.startswith("ANTHROPIC_API_KEY=")]
        CONFIG_FILE.write_text("\n".join(lines)+f"\nANTHROPIC_API_KEY={k}\n")
    except: pass

def api_key(): return _RUNTIME_KEY or os.environ.get("ANTHROPIC_API_KEY","").strip() or _load_cfg()

def ai():
    global _client,_client_key
    import anthropic
    k=api_key()
    if not k: raise ValueError("No API key — click the key icon")
    if _client is None or k!=_client_key:
        _client=anthropic.Anthropic(api_key=k); _client_key=k
    return _client

# ── Mode config ────────────────────────────────────────────
def _text(resp):
    """Extract text from Claude response — skips ThinkingBlock, returns TextBlock.text."""
    for block in resp.content:
        if hasattr(block, 'text'):
            return block.text
    return ""

MODE_CONFIG={
    "reel":{"label":"Instagram Reel","out_w":1080,"out_h":1920,
            "split":"stack","zoom":"face_zoom_in","n_clips":6,"clip_dur":8,
            "transition":"dissolve","crf":22,"preset":"fast"},
    "youtube":{"label":"YouTube Video","out_w":1920,"out_h":1080,
               "split":"side_by_side","zoom":"face_breathe","n_clips":5,"clip_dur":20,
               "transition":"dissolve","crf":20,"preset":"medium"},
}

# ── Core video filter ──────────────────────────────────────
def build_panel_vf(src_w,src_h,out_w,out_h,spk_x,spk_y,L,R,zoom,dur):
    """
    Face-centred crop with proper headroom.

    Key insight: spk_y from Claude is the face CENTRE (eye/nose level).
    We must place it at ~40% from TOP of the crop so the forehead
    (≈15-20% of crop height above centre) is never clipped.

    Tightness kept at 0.82 — less aggressive than 0.88 so there is
    breathing room above and below the face.
    """
    src_w,src_h=int(src_w),int(src_h); ar=out_w/out_h
    tl=int(L*src_w); tr=int(R*src_w); tw=max(4,tr-tl)

    # Base crop from territory width + panel aspect ratio
    cw=tw; ch=int(cw/ar)
    if ch>src_h: ch=src_h; cw=int(ch*ar)

    # Tightness: still tight for zoom modes but with headroom in mind
    tightness = 0.82 if zoom in ("face_zoom_in","face_breathe") else 0.90
    cw=max(4,int(cw*tightness)); ch=max(4,int(cw/ar))
    cw=(cw//2)*2; ch=(ch//2)*2

    # Face pixel position in source
    fx = spk_x * src_w
    fy = spk_y * src_h  # this is face CENTRE (eye level)

    # ── Horizontal: centre crop on face, clamped to territory ───────────────
    cx = int(fx - cw/2)
    cx = max(tl, min(tr-cw, cx))
    if cx+cw > tr: cx = tr-cw
    cx = max(0, min(src_w-cw, cx))

    # ── Vertical: place face centre at 40% from top of crop ─────────────────
    # 40% gives 40% headroom above face centre for forehead/hair.
    # Never goes negative (clamped to 0 = top of frame).
    # Also never pushes chin below bottom of frame.
    FACE_V_POS = 0.40   # face centre sits this far from top of crop
    cy = int(fy - ch * FACE_V_POS)
    cy = max(0, min(src_h-ch, cy))

    return f"crop={cw}:{ch}:{cx}:{cy},scale={out_w}:{out_h},fps=30,setsar=1"

def speaker_bounds(spks):
    xs=[max(0.0,min(1.0,s.get("x",0.5))) for s in spks]; n=len(xs)
    b=[]
    for i in range(n):
        L=0.0 if i==0 else (xs[i-1]+xs[i])/2
        R=1.0 if i==n-1 else (xs[i]+xs[i+1])/2
        b.append((L+0.01 if i>0 else L, R-0.01 if i<n-1 else R))
    return b

def encode_clip(v,out_path,start,end,spks,split,zoom,out_w,out_h,crf=22,preset="fast"):
    # Always ensure upload dir exists — sandbox may reset between requests
    UPLOAD_DIR.mkdir(parents=True,exist_ok=True)
    dur=max(0.1,end-start); has_audio=v.get("has_audio",True)
    ss=sorted(spks[:3],key=lambda s:float(s.get("x",0.5))); n=len(ss)
    v_enc=["-c:v","libx264","-crf",str(crf),"-preset",preset,"-pix_fmt","yuv420p"]
    a_src=(["-map","0:a","-c:a","aac","-b:a","128k","-ar","44100","-ac","2"] if has_audio else
           ["-map","1:a","-c:a","aac","-b:a","64k","-ar","44100","-ac","2","-shortest"])
    tail=["-movflags","+faststart",out_path]
    def inp():
        b=["-ss",str(start),"-to",str(end),"-i",v["path"]]
        if not has_audio: b+=["-f","lavfi","-i","anullsrc=channel_layout=stereo:sample_rate=44100"]
        return b
    def ok(): return r.returncode==0 and os.path.exists(out_path) and os.path.getsize(out_path)>500

    if split=="stack" and n>=2:
        bounds=speaker_bounds(ss); filters=[]
        ph=(out_h//n)//2*2
        for i,s in enumerate(ss):
            vf=build_panel_vf(v["width"],v["height"],out_w,ph,
                              float(s.get("x",0.5)),float(s.get("y",0.35)),
                              *bounds[i],zoom,dur)
            filters.append(f"[0:v]{vf}[p{i}]")
        filters.append("".join(f"[p{i}]" for i in range(n))+f"vstack=inputs={n}[vout]")
        cmd=inp()+["-filter_complex",";".join(filters),"-map","[vout]"]+v_enc+a_src+tail
    elif split=="side_by_side" and n>=2:
        bounds=speaker_bounds(ss); filters=[]
        pw=(out_w//2)//2*2
        for i,s in enumerate(ss):
            vf=build_panel_vf(v["width"],v["height"],pw,out_h,
                              float(s.get("x",0.5)),float(s.get("y",0.35)),
                              *bounds[i],zoom,dur)
            filters.append(f"[0:v]{vf}[p{i}]")
        filters.append("[p0][p1]hstack=inputs=2[vout]")
        cmd=inp()+["-filter_complex",";".join(filters),"-map","[vout]"]+v_enc+a_src+tail
    else:
        sx=float(ss[0].get("x",0.5)) if ss else 0.5
        sy=float(ss[0].get("y",0.35)) if ss else 0.35
        vf=build_panel_vf(v["width"],v["height"],out_w,out_h,sx,sy,0.0,1.0,zoom,dur)
        cmd=inp()+["-vf",vf,"-map","0:v"]+v_enc+a_src+tail
    r=run_ff(*cmd,timeout=120)
    return (True,"") if ok() else (False,ff_err(r))

def stitch(paths,out_path,transition="dissolve"):
    UPLOAD_DIR.mkdir(parents=True,exist_ok=True)
    if not paths: return False,"No clips"
    if len(paths)==1: shutil.copy2(paths[0],out_path); return True,""
    real_durs=[probe_dur(p) or 6.0 for p in paths]
    if transition=="dissolve" and len(paths)<=3:
        td=max(0.05,min(0.2,min(real_durs)/3.0))
        in_args=[]; [in_args.extend(["-i",p]) for p in paths]
        vc,ac,pv,pa,offset=[],[],("[0:v]"),("[0:a]"),0.0; valid=True
        for i in range(1,len(paths)):
            offset=max(0.05,offset+real_durs[i-1]-td)
            if offset>=sum(real_durs)-td: valid=False; break
            xv=f"[xv{i}]" if i<len(paths)-1 else "[vout]"
            xa=f"[xa{i}]" if i<len(paths)-1 else "[aout]"
            vc.append(f"{pv}[{i}:v]xfade=transition=dissolve:duration={td:.3f}:offset={offset:.3f}{xv}")
            ac.append(f"{pa}[{i}:a]acrossfade=d={td:.3f}{xa}")
            pv,pa=xv,xa
        if valid:
            r=run_ff(*in_args,"-filter_complex",";".join(vc+ac),"-map","[vout]","-map","[aout]",
                     "-c:v","libx264","-crf","22","-preset","fast","-pix_fmt","yuv420p",
                     "-c:a","aac","-b:a","128k","-ar","44100","-ac","2",
                     "-movflags","+faststart",out_path,timeout=300)
            if r.returncode==0 and os.path.exists(out_path) and os.path.getsize(out_path)>500:
                return True,""
            try: os.unlink(out_path)
            except: pass
    # Stream-copy concat — instant
    cat=str(UPLOAD_DIR/f"_cat_{uuid.uuid4().hex[:8]}.txt")
    with open(cat,"w") as f: [f.write(f"file '{p}'\n") for p in paths]
    r=run_ff("-f","concat","-safe","0","-i",cat,"-c","copy","-movflags","+faststart",out_path,timeout=120)
    try: os.unlink(cat)
    except: pass
    if r.returncode==0 and os.path.exists(out_path) and os.path.getsize(out_path)>500: return True,""
    # Re-encode fallback
    try: os.unlink(out_path)
    except: pass
    cat2=str(UPLOAD_DIR/f"_cat_{uuid.uuid4().hex[:8]}.txt")
    with open(cat2,"w") as f: [f.write(f"file '{p}'\n") for p in paths]
    r2=run_ff("-f","concat","-safe","0","-i",cat2,
              "-c:v","libx264","-crf","22","-preset","ultrafast","-pix_fmt","yuv420p",
              "-c:a","aac","-b:a","128k","-ar","44100","-ac","2",
              "-movflags","+faststart",out_path,timeout=300)
    try: os.unlink(cat2)
    except: pass
    if r2.returncode!=0: return False,ff_err(r2)
    if not os.path.exists(out_path) or os.path.getsize(out_path)<500: return False,"Output empty"
    return True,""

# ── Preprocessing with hard timeouts ──────────────────────
def _get_transcript(vid_id):
    """Whisper transcription — returns [] gracefully on any failure."""
    v=VIDEOS[vid_id]
    if "transcript_segs" in v: return v["transcript_segs"]
    tmp=str(UPLOAD_DIR/f"_tx_{uuid.uuid4().hex[:8]}.wav")
    try:
        r=run_ff("-i",v["path"],"-vn","-ar","16000","-ac","1","-t","300","-f","wav",tmp,timeout=90)
        if r.returncode!=0: v["transcript_segs"]=[]; return []
        from faster_whisper import WhisperModel
        mdl=WhisperModel("base",device="cpu",compute_type="int8")
        raw,_=mdl.transcribe(tmp,beam_size=3,vad_filter=True)
        segs=[{"start":round(s.start,2),"end":round(s.end,2),"text":s.text.strip()} for s in raw]
        v["transcript_segs"]=segs; return segs
    except: v["transcript_segs"]=[]; return []
    finally:
        try: os.unlink(tmp)
        except: pass

def _get_speakers(vid_id):
    """Claude vision speaker detection — returns [] gracefully."""
    v=VIDEOS[vid_id]
    if "speakers" in v: return v["speakers"]
    frames=[]
    for t in [v["duration"]*0.15, v["duration"]*0.5, v["duration"]*0.82]:
        img=frame_b64(v["path"],min(t,v["duration"]-0.1),320)
        if img: frames.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}})
    if not frames: v["speakers"]=[]; return []
    try:
        resp=ai().messages.create(model="claude-sonnet-4-20250514",max_tokens=400,
            messages=[{"role":"user","content":frames+[{"type":"text","text":
                "Detect ALL visible speakers/people. "
                "x = horizontal face centre (0=left, 1=right). "
                "y = vertical position of the EYES (not face centre, not chin) — "
                "    eyes are typically at 30-45% of frame height. "
                "Sort left-to-right by x. "
                "Return ONLY JSON: {speakers:[{id,label,x,y}]}"}]}])
        m=re.search(r"\{.*\}",_text(resp),re.DOTALL)
        spks=json.loads(m.group()).get("speakers",[]) if m else []
    except: spks=[]
    v["speakers"]=spks; return spks

def preprocess_parallel(vid_id, tx_timeout=50, spk_timeout=25):
    """
    Run transcription + speaker detection in parallel with individual timeouts.
    Returns (segs, speakers) — empty lists if either times out or fails.
    Never blocks the pipeline.
    """
    segs=[]; speakers=[]
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_tx  = ex.submit(_get_transcript, vid_id)
        fut_spk = ex.submit(_get_speakers,   vid_id)
        try:    segs     = fut_tx.result(timeout=tx_timeout)
        except: segs     = []
        try:    speakers = fut_spk.result(timeout=spk_timeout)
        except: speakers = []
    return segs, speakers

def snap_to(t, cuts):
    near=[(abs(c-t),c) for c in cuts if abs(c-t)<=4]
    return round(min(near)[1],2) if near else round(t,2)

def fmt_tx(segs,n=3500):
    t="\n".join(f"[{s['start']:.1f}s] {s['text'].strip()}" for s in segs)
    return t[:n]

# ═══════════════════════════════════════════════════════════
#  PIPELINE
# ═══════════════════════════════════════════════════════════
def _ordered_spks(speakers, primary_idx, split):
    """
    Re-order speakers so the primary speaker is first.
    For PiP: primary=main (full frame), secondary=pip (inset).
    For focused: only return the primary speaker.
    """
    if not speakers: return speakers
    spks = list(speakers)
    primary_idx = max(0, min(primary_idx, len(spks)-1))
    if split == "focused":
        return [spks[primary_idx]]
    if split == "pip" and len(spks) >= 2:
        # primary goes first (main panel), others follow (pip)
        ordered = [spks[primary_idx]] + [s for i,s in enumerate(spks) if i != primary_idx]
        return ordered
    # For stack/side_by_side: re-sort so primary is first visually
    if primary_idx > 0:
        ordered = [spks[primary_idx]] + [s for i,s in enumerate(spks) if i != primary_idx]
        return ordered
    return spks

FOCUS_GOALS = {
    "best_moments": "pick the highest energy, most visually compelling and emotionally impactful moments — scroll-stopping quality",
    "hook_first":   "prioritise the most attention-grabbing hook in the first clip, then build energy progressively",
    "storytelling": "build a clear narrative arc: problem → solution → result, cohesive story from start to finish",
    "educational":  "select moments that deliver maximum value and clarity — key points, demonstrations, insights",
    "highlights":   "capture the best highlights and standout moments that represent the full video in a tight edit",
}

def run_pipeline(vid_id, mode, job_id, overrides):
    cfg  = {**MODE_CONFIG[mode]}
    n_clips   = int(overrides.get("nClips",   cfg["n_clips"]))
    clip_dur  = float(overrides.get("clipDur",  cfg["clip_dur"]))
    focus     = overrides.get("focus", "best_moments")
    quality   = overrides.get("quality", "standard")
    # Layout override — user can pick stack/side_by_side/pip/focused regardless of mode default
    layout    = overrides.get("layout", cfg["split"])
    cfg["split"] = layout
    # For PiP and focused, which speaker is primary
    primary_spk = int(overrides.get("primarySpeaker", 0))
    if quality == "draft":   cfg["crf"]=28; cfg["preset"]="ultrafast"
    elif quality == "high":  cfg["crf"]=18; cfg["preset"]="medium"
    out_w,out_h = cfg["out_w"],cfg["out_h"]
    goal = FOCUS_GOALS.get(focus, FOCUS_GOALS["best_moments"])

    def upd(**kw): JOBS[job_id].update(**kw)

    try:
        # ── 1. Parallel pre-process (with timeouts — never hangs) ──────────
        upd(progress=5, step="🎙 Detecting speakers…")
        segs, speakers = preprocess_parallel(
            vid_id,
            tx_timeout  = 50,   # transcription: 50s max then continue
            spk_timeout = 25,   # speakers: 25s max then continue
        )
        spk_note = f"{len(speakers)} speaker(s)" if speakers else "speakers not detected"
        tx_note  = f"{len(segs)} segments" if segs else "no transcript"
        upd(progress=26, step=f"✅ {spk_note} · {tx_note}")
        cuts = sorted({s["start"] for s in segs} | {s["end"] for s in segs})

        # ── 2. Plan clips (visual + transcript + speakers in one call) ─────
        upd(progress=29, step="🧠 Planning best moments…")
        v = VIDEOS[vid_id]

        # Extract 4 evenly-spaced frames for visual context
        plan_frames=[]
        for i in range(4):
            t=v["duration"]*(i+0.5)/4
            img=frame_b64(v["path"],t,300)
            if img:
                plan_frames.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}})
                plan_frames.append({"type":"text","text":f"Frame at t={t:.1f}s"})

        spk_ctx = ("\nDETECTED SPEAKERS:\n" +
                   "\n".join(f"  {s.get('label','?')} — face x={s.get('x',0.5):.2f} y={s.get('y',0.35):.2f}"
                             for s in speakers)) if speakers else "\n(No speakers detected — use centre crop)"

        tx_ctx = (f"\nTRANSCRIPT:\n{fmt_tx(segs)}\n"
                  "RULE: align clip start to sentence START, end to sentence END.") if segs else ""

        prompt = (
            f"Video editor for {cfg['label']} ({out_w}x{out_h}).\n"
            f"Plan exactly {n_clips} clips of ~{clip_dur}s each from this {v['duration']:.1f}s video.\n"
            f"FOCUS: {goal}\n"
            f"Quality: {quality}{spk_ctx}{tx_ctx}\n\n"
            f"STRUCTURE:\n"
            f"  Clip 1 = most attention-grabbing opening (hook)\n"
            f"  Clips 2-{max(2,n_clips-1)} = highest quality moments matching the focus\n"
            f"  Clip {n_clips} = strong natural ending\n\n"
            "Score the 4 frames above 0-10 for visual energy to help pick windows.\n"
            "IMPORTANT: choose moments spread across the full video, not just the start.\n\n"
            "Return ONLY compact JSON:\n"
            '{"clips":[{"start":0.0,"end":8.0,"label":"Hook","role":"hook","why":"reason"}],'
            '"narrativeArc":"one sentence"}'
        )

        resp = ai().messages.create(
            model="claude-sonnet-4-20250514", max_tokens=2000,
            messages=[{"role":"user","content":plan_frames+[{"type":"text","text":prompt}]}])

        pm = re.search(r"\{.*\}", _text(resp), re.DOTALL)
        if not pm: upd(status="error",error="AI returned no clip plan"); return
        plan = json.loads(pm.group())
        clips = plan.get("clips",[])
        if not clips: upd(status="error",error="AI plan empty"); return

        # Snap boundaries to transcript cuts if available
        snapped=[]
        for c in clips:
            s = snap_to(float(c.get("start",0)), cuts) if cuts else max(0.0,float(c.get("start",0)))
            e = snap_to(float(c.get("end",clip_dur)), cuts) if cuts else float(c.get("end",clip_dur))
            s=max(0.0,s); e=min(v["duration"],max(e,s+1.0))
            snapped.append({**c,"start":s,"end":e})

        upd(progress=38, step=f"🎬 Encoding {len(snapped)} clips…",
            narrativeArc=plan.get("narrativeArc",""))

        # ── 3. Parallel clip encoding ──────────────────────────────────────
        enc={}; done=0; failed=None

        def _enc(args):
            idx,c=args; out_c=str(UPLOAD_DIR/f"clip_{uuid.uuid4().hex[:8]}.mp4")
            ok,err=encode_clip(v,out_c,c["start"],c["end"],
                               spks=_ordered_spks(speakers,primary_spk,cfg["split"]),
                               split=cfg["split"],zoom=cfg["zoom"],
                               out_w=out_w,out_h=out_h,crf=cfg["crf"],preset=cfg["preset"])
            return idx,ok,err,out_c

        with ThreadPoolExecutor(max_workers=min(3,len(snapped))) as ex:
            futs={ex.submit(_enc,(i,c)):i for i,c in enumerate(snapped)}
            for fut in as_completed(futs):
                idx,ok,err,out_c=fut.result(); enc[idx]=(ok,err,out_c); done+=1
                upd(progress=38+int(done/len(snapped)*47), step=f"🎬 Encoded {done}/{len(snapped)}")
                if not ok and failed is None: failed=f"Clip {idx+1}: {err}"

        if failed: upd(status="error",error=failed); return

        paths=[enc[i][2] for i in range(len(snapped))]

        # ── 4. Stitch ──────────────────────────────────────────────────────
        upd(progress=87,step="✨ Stitching final video…")
        out=str(UPLOAD_DIR/f"{mode}_{uuid.uuid4().hex[:8]}.mp4")
        ok,err=stitch(paths,out,cfg["transition"])
        for p in paths:
            try: os.unlink(p)
            except: pass
        if not ok: upd(status="error",error=f"Stitch: {err}"); return

        eid=str(uuid.uuid4())
        EXPORTS[eid]={"path":out,"label":f"clipforge_{mode}_{focus}.mp4"}
        def _exp(): time.sleep(600); [os.unlink(out) if os.path.exists(out) else None]; EXPORTS.pop(eid,None)
        threading.Thread(target=_exp,daemon=True).start()

        upd(status="done",progress=100,step="✅ Ready!",exportId=eid,
            clips=[{"label":c.get("label",""),"role":c.get("role",""),
                    "start":c["start"],"end":c["end"],"why":c.get("why","")} for c in snapped],
            narrativeArc=plan.get("narrativeArc",""),
            speakers=len(speakers), transcribed=len(segs)>0, mode=mode, focus=focus)

    except Exception as e:
        upd(status="error",error=str(e))

# ═══════════════════════════════════════════════════════════
#  ROUTES
# ═══════════════════════════════════════════════════════════
@app.route("/")
def index(): return render_template("index.html")

@app.route("/set_key",methods=["POST"])
def set_key():
    global _RUNTIME_KEY,_client,_client_key
    k=(request.json or {}).get("key","").strip()
    if not k: return jsonify({"error":"Empty"}),400
    _RUNTIME_KEY=k;_client=None;_client_key=""; _save_cfg(k)
    return jsonify({"ok":True})

@app.route("/get_key_status")
def get_key_status():
    k=api_key()
    return jsonify({"set":bool(k),"source":"runtime" if _RUNTIME_KEY else
                    "env" if os.environ.get("ANTHROPIC_API_KEY") else
                    "file" if _load_cfg() else "none"})

@app.route("/upload_init",methods=["POST"])
def upload_init():
    d=request.json or {}; uid=uuid.uuid4().hex
    cd=UPLOAD_DIR/f"_ch_{uid}"; cd.mkdir(parents=True,exist_ok=True)
    CHUNK_SESSIONS[uid]={"dir":str(cd),"filename":d.get("filename","video.mp4"),
                          "totalChunks":int(d.get("totalChunks",1)),"received":set()}
    return jsonify({"uploadId":uid})

@app.route("/upload_chunk",methods=["POST"])
def upload_chunk():
    uid=request.form.get("uploadId","")
    if uid not in CHUNK_SESSIONS: return jsonify({"error":"Unknown"}),400
    sess=CHUNK_SESSIONS[uid]; idx=int(request.form.get("chunkIndex",0))
    chunk=request.files.get("chunk")
    if not chunk: return jsonify({"error":"No chunk"}),400
    chunk.save(str(Path(sess["dir"])/f"chunk_{idx:06d}"))
    sess["received"].add(idx)
    return jsonify({"ok":True,"received":len(sess["received"]),"total":sess["totalChunks"],
                    "done":len(sess["received"])>=sess["totalChunks"]})

@app.route("/upload_finalize",methods=["POST"])
def upload_finalize():
    uid=(request.json or {}).get("uploadId","")
    if uid not in CHUNK_SESSIONS: return jsonify({"error":"Unknown"}),400
    sess=CHUNK_SESSIONS.pop(uid); cd=Path(sess["dir"]); tot=sess["totalChunks"]
    if len(sess["received"])<tot: return jsonify({"error":"Missing chunks"}),400
    ext=Path(sess["filename"]).suffix or ".mp4"; vid_id=uuid.uuid4().hex
    final=UPLOAD_DIR/f"{vid_id}{ext}"
    try:
        with open(str(final),"wb") as out:
            for i in range(tot):
                with open(str(cd/f"chunk_{i:06d}"),"rb") as ch: shutil.copyfileobj(ch,out,length=4*1024*1024)
    finally: shutil.rmtree(str(cd),ignore_errors=True)
    try: meta=probe(str(final))
    except Exception as e: return jsonify({"error":f"Probe failed: {e}"}),500
    if meta["duration"]<=0 or meta["width"]==0: return jsonify({"error":"Invalid video"}),400
    VIDEOS[vid_id]={**meta,"id":vid_id,"path":str(final),"name":sess["filename"]}
    return jsonify({k:v for k,v in VIDEOS[vid_id].items() if k!="path"})

@app.route("/video/<vid_id>")
def serve_video(vid_id):
    if vid_id in EXPORTS: path=EXPORTS[vid_id]["path"]
    elif vid_id in VIDEOS: path=VIDEOS[vid_id]["path"]
    else: return "Not found",404
    if not os.path.exists(path): return "Missing",404
    fs=os.path.getsize(path); rh=request.headers.get("Range","")
    m=re.search(r"bytes=(\d*)-(\d*)",rh)
    if m:
        s=int(m[1]) if m[1] else 0; e=int(m[2]) if m[2] else min(s+4*1024*1024-1,fs-1)
        e=min(e,fs-1); ln=e-s+1
        def _s():
            with open(path,"rb") as fh:
                fh.seek(s); rem=ln
                while rem>0:
                    ch=fh.read(min(65536,rem))
                    if not ch: break
                    rem-=len(ch); yield ch
        return Response(_s(),206,headers={"Content-Range":f"bytes {s}-{e}/{fs}",
                        "Accept-Ranges":"bytes","Content-Length":str(ln),"Content-Type":"video/mp4"})
    return send_file(path,mimetype="video/mp4",conditional=True)

@app.route("/thumb")
def thumb():
    vid_id=request.args.get("id","")
    if vid_id not in VIDEOS: return "Not found",404
    v=VIDEOS[vid_id]
    if v.get("_thumb"): return Response(base64.b64decode(v["_thumb"]),mimetype="image/jpeg")
    d=frame_b64(v["path"],min(v["duration"]*0.1,v["duration"]-0.1),220)
    if not d: return "Failed",500
    v["_thumb"]=d
    return Response(base64.b64decode(d),mimetype="image/jpeg")

@app.route("/detect_speakers",methods=["POST"])
def detect_speakers():
    """
    Detect speakers in a video and return their positions + an annotated preview frame.
    Called automatically after upload — results cached on VIDEOS[id].
    """
    d=request.json or {}; vid_id=d.get("id","")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    v=VIDEOS[vid_id]
    # Use cached result if available
    # Force re-detect if user explicitly calls this endpoint (not cached pipeline call)
    force = d.get("force", False)
    if not force and "speakers" in v and v["speakers"]:
        t=v["duration"]*0.4
        preview=frame_b64(v["path"],min(t,v["duration"]-0.1),600)
        return jsonify({"speakers":v["speakers"],"preview":preview,"cached":True})
    # Clear stale cache before fresh detection
    v.pop("speakers", None)
    # Extract 3 frames for detection
    frames=[]; preview_img=""
    for i,frac in enumerate([0.15,0.5,0.82]):
        t=v["duration"]*frac
        img=frame_b64(v["path"],min(t,v["duration"]-0.1),400)
        if img:
            frames.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":img}})
            frames.append({"type":"text","text":f"Frame {i+1} at {t:.1f}s"})
            if not preview_img: preview_img=img
    if not frames: return jsonify({"speakers":[],"preview":"","note":"No frames extracted"}),200
    try:
        resp=ai().messages.create(model="claude-sonnet-4-20250514",max_tokens=600,
            messages=[{"role":"user","content":frames+[{"type":"text","text":
                "Detect ALL visible people/speakers in these frames. "
                "For each person: "
                "  label = descriptive name (Host, Guest, Speaker 1, etc) "
                "  x = horizontal centre of face as 0.0-1.0 (0=left edge, 1=right edge) "
                "  y = vertical position of the EYES as 0.0-1.0 (0=top, 1=bottom). "
                "      Eyes are typically at 25-45% of frame height. "
                "      Do NOT use chin or face centre — use eye level. "
                "Sort left-to-right by x. "
                "Return ONLY JSON: {speakers:[{id,label,x,y,description}]}"}]}])
        m=re.search(r"\{.*\}",_text(resp),re.DOTALL)
        spks=json.loads(m.group()).get("speakers",[]) if m else []
    except Exception as e:
        return jsonify({"error":str(e),"speakers":[],"preview":preview_img}),500
    v["speakers"]=spks
    # Get a good preview frame (middle of video)
    t=v["duration"]*0.4
    preview=frame_b64(v["path"],min(t,v["duration"]-0.1),600)
    return jsonify({"speakers":spks,"preview":preview or preview_img,"cached":False})

@app.route("/download/<eid>")
def download(eid):
    if eid not in EXPORTS: return "Not found",404
    e=EXPORTS[eid]
    if not os.path.exists(e["path"]): return "Expired",410
    return send_file(e["path"],as_attachment=True,download_name=e["label"],mimetype="video/mp4")

@app.route("/generate",methods=["POST"])
def generate():
    d=request.json or {}; vid_id=d.get("id",""); mode=d.get("mode","reel")
    if vid_id not in VIDEOS: return jsonify({"error":"Video not found"}),404
    if mode not in MODE_CONFIG: return jsonify({"error":"Invalid mode"}),400
    overrides={k:d[k] for k in ("nClips","clipDur","focus","quality","layout","primarySpeaker") if k in d}
    job_id=uuid.uuid4().hex
    JOBS[job_id]={"status":"running","step":"Starting…","progress":0,"exportId":None,"error":None,"mode":mode}
    threading.Thread(target=run_pipeline,args=(vid_id,mode,job_id,overrides),daemon=True).start()
    return jsonify({"jobId":job_id})

@app.route("/job_status/<job_id>")
def job_status(job_id):
    if job_id not in JOBS: return jsonify({"error":"Not found"}),404
    return jsonify(JOBS[job_id])

if __name__=="__main__":
    try: ff=ffmpeg(); fs=f"OK: {ff}"
    except RuntimeError as e: fs=f"MISSING: {e}"
    print(f"\n{'='*50}\n ClipForge Pro\n{'='*50}")
    print(f" ffmpeg : {fs}")
    print(f" key    : {'SET' if api_key() else 'NOT SET - click key icon'}")
    print(f" url    : http://localhost:5000\n{'='*50}\n")
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", debug=False, port=port, threaded=True)
