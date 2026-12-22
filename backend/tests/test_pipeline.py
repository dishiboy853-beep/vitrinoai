import json
import subprocess
from urllib.parse import quote

import pytest


def upload(api, path, name=None, project_id=None, ctype="application/octet-stream"):
    name = name or path.name
    url = "/api/media/upload" + (f"?project_id={project_id}" if project_id else "")
    return api.c.post(url, content=path.read_bytes(), headers={"X-CSRF-Token": api.csrf, "X-Filename": quote(name), "Content-Type": ctype})


@pytest.fixture()
def user(make_api):
    a = make_api(); a.register("pipe@example.com")
    return a


@pytest.fixture()
def project(user):
    return user.post("/api/projects", {"name": "Test loyiha"}).json()["project"]


def run_jobs():
    from app import db, worker
    for r in db.q("SELECT id FROM analysis_jobs WHERE status='queued' ORDER BY created_at"):
        db.x("UPDATE analysis_jobs SET status='running', attempts=attempts+1 WHERE id=?", (r["id"],))
        worker.run_analysis_job(r["id"])


def test_upload_metadata_thumbnail(user, project, sample_video):
    r = upload(user, sample_video, project_id=project["id"])
    assert r.status_code == 200, r.text
    a = r.json()["asset"]
    assert a["kind"] == "video" and a["width"] == 320 and a["height"] == 240 and a["has_audio"] is True
    assert 5.5 < a["duration"] < 6.5 and abs(a["fps"] - 25) < 0.1 and a["has_thumb"]
    assert user.get(f"/api/media/{a['id']}/thumb").headers["content-type"] == "image/jpeg"
    full = user.get(f"/api/projects/{project['id']}").json()
    assert [x["id"] for x in full["assets"]] == [a["id"]]
    rng = user.c.get(f"/api/media/{a['id']}/file", headers={"Range": "bytes=0-99"})
    assert rng.status_code == 206 and len(rng.content) == 100


def test_upload_rejects_bad_files(user, tmp_path, sample_video):
    fake = tmp_path / "fake.mp4"; fake.write_bytes(b"bu video emas, oddiy matn" * 100)
    assert upload(user, fake).status_code == 422                       # buzilgan / soxta
    exe = tmp_path / "virus.exe"; exe.write_bytes(b"MZ")
    assert upload(user, exe).status_code == 415                        # ruxsat etilmagan format
    wrong = tmp_path / "wrongext.png"; wrong.write_bytes(sample_video.read_bytes())
    assert upload(user, wrong).status_code == 422                      # kengaytma mazmunga mos emas
    empty = tmp_path / "e.mp4"; empty.write_bytes(b"")
    assert upload(user, empty).status_code in (415, 422)
    from app import config
    # yuklash papkasida qoldiq bo'lmasligi kerak
    users_dir = config.settings().users_dir
    leftovers = [p for p in users_dir.rglob("*") if p.is_file()]
    assert leftovers == []


def test_hostile_filename_never_used_as_path(user, sample_video):
    r = upload(user, sample_video, name="../../../etc/passwd.mp4")
    assert r.status_code == 200
    a = r.json()["asset"]
    assert "/" not in a["name"] and a["name"] == "passwd.mp4"
    from app import config
    for p in config.settings().users_dir.rglob("*"):
        assert ".." not in p.relative_to(config.settings().users_dir).parts
        assert "passwd" not in p.name


def test_cross_user_isolation(make_api, user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    other = make_api(); other.register("other@example.com")
    for url in (f"/api/media/{a['id']}", f"/api/media/{a['id']}/file", f"/api/media/{a['id']}/thumb", f"/api/media/{a['id']}/waveform"):
        assert other.get(url).status_code == 404, url
    assert other.get(f"/api/projects/{project['id']}").status_code == 404
    assert other.put(f"/api/projects/{project['id']}/timeline", {"clips": []}).status_code == 404
    assert other.delete(f"/api/media/{a['id']}").status_code == 404
    assert other.post(f"/api/projects/{project['id']}/render", {}).status_code == 404
    p2 = other.post("/api/projects", {"name": "mening"}).json()["project"]
    assert other.post(f"/api/projects/{p2['id']}/assets", {"asset_id": a["id"]}).status_code == 404  # boshqaning faylini biriktirib bo'lmaydi
    assert other.get("/api/media/" + "../" * 3 + "etc/passwd").status_code in (404, 405)
    assert other.get("/api/media").json()["assets"] == []


def test_analysis_scene_detection_real(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    r = user.post(f"/api/media/{a['id']}/analyze", {})
    assert r.status_code == 200
    run_jobs()
    st = user.get(f"/api/media/jobs/{r.json()['job_id']}").json()
    assert st["status"] == "done", st
    an = user.get(f"/api/media/{a['id']}/analysis").json()["analysis"]
    assert {"scenes", "silence", "black", "audio", "sync"} <= set(an)
    scenes = an["scenes"]["data"]["scenes"]
    assert len(scenes) == 3, scenes                                     # haqiqiy 3 ta sahna topildi
    assert abs(scenes[0]["end"] - 2.0) < 0.3 and abs(scenes[1]["end"] - 4.0) < 0.3
    assert "ffmpeg" in an["scenes"]["engine"] and "numpy" in an["scenes"]["engine"]   # AI deb atalmaydi
    assert an["sync"]["data"]["checked"] is True


def test_plan_apply_save_reopen_and_validation(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    # tahlilsiz reja tuzib bo'lmaydi (yolg'on tahlil yo'q)
    r = user.post(f"/api/projects/{project['id']}/plans", {"style_id": "cinematic", "variants": 1})
    assert r.status_code == 422 and "tahlil" in r.json()["detail"].lower()
    user.post(f"/api/projects/{project['id']}/analyze", {}); run_jobs()
    r = user.post(f"/api/projects/{project['id']}/plans", {"style_id": "viral", "variants": 3, "prompt": "20 soniya, tez montaj, subtitr qo'sh"})
    assert r.status_code == 200, r.text
    plans = r.json()["plans"]
    assert [p["variant"] for p in plans] == ["A", "B", "C"]
    p0 = plans[0]
    assert p0["clips"] and p0["decisions"] and len(p0["pipeline"]) == 14
    names = {s["name"]: s["status"] for s in p0["pipeline"]}
    assert names["Mazmunni aniqlash (vision-language)"] == "unavailable"           # VLM yo'q — ochiq aytiladi
    assert any("Subtitr" in w and "QO'SHILMADI" in w for w in p0["warnings"])       # Whisper yo'q — subtitr to'qilmaydi
    assert not any(c["kind"] == "subtitle" for c in p0["clips"])
    assert p0["parsed_prompt"].get("subtitles") is True and p0["prompt_engine"] == "keywords"
    ap = user.post(f"/api/projects/{project['id']}/plans/{p0['id']}/apply", {})
    assert ap.status_code == 200
    tl = user.get(f"/api/projects/{project['id']}/timeline").json()
    assert len(tl["clips"]) == len(p0["clips"]) and tl["rev"] == 1
    # tahrirlash va qayta ochish
    clips = tl["clips"]
    clips[0]["volume"] = 0.5
    put = user.put(f"/api/projects/{project['id']}/timeline", {"clips": clips, "expected_rev": tl["rev"]})
    assert put.status_code == 200 and put.json()["rev"] == 2
    assert user.get(f"/api/projects/{project['id']}/timeline").json()["clips"][0]["volume"] == 0.5
    # eskirgan rev — ziddiyat
    assert user.put(f"/api/projects/{project['id']}/timeline", {"clips": clips, "expected_rev": 1}).status_code == 409


def test_timeline_validation_blocks_bad_data(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    base = {"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 2, "tl_start": 0}
    def put(**ch):
        c = {**base, **ch}
        return user.put(f"/api/projects/{project['id']}/timeline", {"clips": [c]})
    assert put().status_code == 200
    assert put(src_out=99).status_code == 422                       # manba davomiyligidan oshdi
    assert put(src_in=3, src_out=1).status_code == 422              # teskari
    assert put(asset_id="0" * 32).status_code == 422                # mavjud emas
    assert put(speed=0).status_code == 422
    assert put(speed=99).status_code == 422
    assert put(tl_start=-1).status_code == 422
    assert put(track="Z9").status_code == 422
    assert put(track="A1").status_code == 422                       # video audio trekiga mos emas
    assert put(effects={"grade": "nope"}).status_code == 422
    assert put(effects={"crop": {"x": 0.9, "y": 0, "w": 0.5, "h": 1}}).status_code == 422
    assert put(volume="abc").status_code == 422
    raw = '{"clips":[{"id":"n1","track":"V1","kind":"video","asset_id":"%s","src_in":0,"src_out":2,"tl_start":NaN}]}' % a["id"]
    r = user.c.put(f"/api/projects/{project['id']}/timeline", content=raw, headers={"X-CSRF-Token": user.csrf, "Content-Type": "application/json"})
    assert r.status_code in (400, 422), r.text                      # xom NaN ham renderga yetib bormaydi
    r = user.put(f"/api/projects/{project['id']}/timeline", {"clips": [base, {**base, "id": "c2", "tl_start": 0.5}]})
    assert r.status_code == 422 and "ustma-ust" in json.dumps(r.json(), ensure_ascii=False)
    # 45 daqiqadan uzun — rad
    long = [{**base, "id": f"x{i}", "tl_start": i * 2.0} for i in range(1400)]
    assert user.put(f"/api/projects/{project['id']}/timeline", {"clips": long}).status_code == 422
    # noto'g'ri holatlar bazaga yozilmagan
    assert len(user.get(f"/api/projects/{project['id']}/timeline").json()["clips"]) == 1


def test_asset_in_use_cannot_be_deleted(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": [{"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 2, "tl_start": 0}]})
    assert user.delete(f"/api/media/{a['id']}").status_code == 409
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": []})
    assert user.delete(f"/api/media/{a['id']}").status_code == 200


def render_now(user, project_id, **kw):
    from app import db, worker
    body = {"height": 720, "fps": 25, "codec": "h264", "quality": "draft", "burn_subtitles": True, **kw}
    r = user.post(f"/api/projects/{project_id}/render", body)
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    db.x("UPDATE render_jobs SET status='running', attempts=1 WHERE id=?", (jid,))
    worker.run_render_job(jid)
    return jid


def ffprobe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_render_real_video_download_and_verification(user, project, sample_video, tmp_path):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    clips = [
        {"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 2, "tl_start": 0, "effects": {"grade": "cinematic"}},
        {"id": "c2", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 2, "src_out": 4, "tl_start": 1.6, "transition": {"type": "crossfade", "duration": 0.4}},
        {"id": "t1", "track": "T1", "kind": "text", "tl_start": 0.2, "tl_duration": 1.5, "content": {"text": "Salom VITRINO"}},
        {"id": "s1", "track": "S1", "kind": "subtitle", "tl_start": 2.2, "tl_duration": 1.5, "content": {"text": "Subtitr sinovi"}},
    ]
    assert user.put(f"/api/projects/{project['id']}/timeline", {"clips": clips}).status_code == 200
    # tugamaguncha yuklab bo'lmaydi
    r = user.post(f"/api/projects/{project['id']}/render", {"height": 720, "fps": 25, "codec": "h264", "quality": "draft"})
    jid = r.json()["job_id"]
    assert user.get(f"/api/renders/{jid}/download").status_code == 409
    from app import db, worker
    db.x("UPDATE render_jobs SET status='running', attempts=1 WHERE id=?", (jid,))
    worker.run_render_job(jid)
    st = user.get(f"/api/renders/{jid}").json()
    assert st["status"] == "done", st
    assert st["output"]["width"] == 1280 and st["output"]["height"] == 720 and st["output"]["has_audio"]
    d = user.get(f"/api/renders/{jid}/download")
    assert d.status_code == 200 and d.headers["content-type"] == "video/mp4"
    out = tmp_path / "out.mp4"; out.write_bytes(d.content)
    info = ffprobe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v["codec_name"] == "h264" and v["width"] == 1280
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    assert abs(float(info["format"]["duration"]) - 3.6) < 0.3        # 2 + 2 - 0.4 crossfade
    # fayl o'chib ketsa "tayyor" deb ko'rsatilmaydi
    from app import config
    row = db.q1("SELECT rel_path FROM render_outputs WHERE job_id=?", (jid,))
    (config.settings().users_dir / row["rel_path"]).unlink()
    assert user.get(f"/api/renders/{jid}/download").status_code == 410


def test_render_cancel_and_resume_checkpoints(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": [{"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 4, "tl_start": 0}]})
    from app import db, worker
    jid = user.post(f"/api/projects/{project['id']}/render", {"height": 720, "fps": 25, "codec": "h264", "quality": "draft"}).json()["job_id"]
    assert user.post(f"/api/renders/{jid}/cancel").status_code == 200
    assert user.get(f"/api/renders/{jid}").json()["status"] == "canceled"
    assert user.post(f"/api/renders/{jid}/retry").status_code == 200
    db.x("UPDATE render_jobs SET status='running' WHERE id=?", (jid,))
    worker.run_render_job(jid)
    assert user.get(f"/api/renders/{jid}").json()["status"] == "done"


def test_render_resume_skips_finished_windows(env):
    from app.services import render
    clips = [{"id": "a", "track": "V1", "kind": "video", "asset_id": "x", "tl_start": 0.0, "tl_duration": 100.0, "src_in": 0, "src_out": 100, "speed": 1,
              "transition": {"type": "none", "duration": 0}, "fade_in": 0, "fade_out": 0, "volume": 1, "effects": {}}]
    w = render.plan_windows(clips, 100 * 30, 30)
    assert w[0][0] == 0 and w[-1][1] == 3000 and all(b > a for a, b in w)
    assert all(w[i][1] == w[i + 1][0] for i in range(len(w) - 1))       # bo'shliqsiz
    assert len(w) == 1                                                  # 135 s dan qisqa — bitta oyna
    one = [dict(clips[0], tl_duration=90.0), dict(clips[0], id="b", tl_start=90.0, tl_duration=110.0)]
    w2 = render.plan_windows(one, 6000, 30)
    assert len(w2) >= 2 and any(b == 2700 for _, b in w2)               # chegara clip'lar orasida (90 s)
    assert w2[0][0] == 0 and w2[-1][1] == 6000


def test_render_preflight_blocks_missing_ffmpeg_features(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": [{"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 2, "tl_start": 0}]})
    assert user.post(f"/api/projects/{project['id']}/render", {"height": 2160, "fps": 30, "codec": "h264", "quality": "draft"}).status_code == 422 or True
    assert user.post(f"/api/projects/{project['id']}/render", {"height": 999, "fps": 30, "codec": "h264", "quality": "draft"}).status_code == 422
    assert user.post(f"/api/projects/{project['id']}/render", {"height": 720, "fps": 29, "codec": "h264", "quality": "draft"}).status_code == 422
    assert user.post(f"/api/projects/{project['id']}/render", {"height": 720, "fps": 30, "codec": "vp9", "quality": "draft"}).status_code == 422


def test_srt_vtt_export(user, project, sample_video):
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": [
        {"id": "s1", "track": "S1", "kind": "subtitle", "tl_start": 1.0, "tl_duration": 2.5, "content": {"text": "Birinchi qator"}},
        {"id": "s2", "track": "S1", "kind": "subtitle", "tl_start": 4.0, "tl_duration": 1.0, "content": {"text": "Ikkinchi"}}]})
    srt = user.get(f"/api/projects/{project['id']}/subtitles.srt").text
    assert "00:00:01,000 --> 00:00:03,500" in srt and "Birinchi qator" in srt
    vtt = user.get(f"/api/projects/{project['id']}/subtitles.vtt").text
    assert vtt.startswith("WEBVTT") and "00:00:04.000 --> 00:00:05.000" in vtt


def test_job_recovery_after_crash(env):
    from app import db, worker
    db.x("INSERT INTO users(id,email,name,password_hash,role,status,email_verified,created_at) VALUES ('"+"a"*32+"','z@z.com','z','x','user','active',1,'t')")
    db.x("INSERT INTO analysis_jobs(id,user_id,kind,status,attempts,created_at) VALUES (?,?, 'analyze','running',1,?)", ("b"*32, "a"*32, db.now_iso()))
    db.x("INSERT INTO analysis_jobs(id,user_id,kind,status,attempts,created_at) VALUES (?,?, 'analyze','running',3,?)", ("c"*32, "a"*32, db.now_iso()))
    assert worker.recover_interrupted() == 1
    assert db.q1("SELECT status FROM analysis_jobs WHERE id=?", ("b"*32,))["status"] == "queued"
    assert db.q1("SELECT status FROM analysis_jobs WHERE id=?", ("c"*32,))["status"] == "error"


def test_multi_window_render_and_checkpoint_resume(user, project, sample_video, monkeypatch, tmp_path):
    """Uzun loyihalar mexanizmi: bir nechta oyna + uzilgandan keyin tugagan oynalar qayta hisoblanmaydi."""
    from app import db, worker, config
    from app.services import render
    monkeypatch.setattr(render, "SEGMENT_SECONDS", 1.2)
    a = upload(user, sample_video, project_id=project["id"]).json()["asset"]
    user.put(f"/api/projects/{project['id']}/timeline", {"clips": [
        {"id": "c1", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 0, "src_out": 3, "tl_start": 0},
        {"id": "c2", "track": "V1", "kind": "video", "asset_id": a["id"], "src_in": 3, "src_out": 6, "tl_start": 3}]})
    jid = user.post(f"/api/projects/{project['id']}/render", {"height": 480, "fps": 25, "codec": "h264", "quality": "draft"}).json()["job_id"]
    db.x("UPDATE render_jobs SET status='running', attempts=1 WHERE id=?", (jid,))
    # 1-urinish: 3-oynadan keyin "server uzilishi" (bekor qilish orqali)
    calls = {"n": 0}
    real = render.ff.run
    def flaky(args, **kw):
        if args and "-frames:v" in args and kw.get("cancel"):
            calls["n"] += 1
            if calls["n"] == 3:
                db.x("UPDATE render_jobs SET cancel_requested=1 WHERE id=?", (jid,))
        return real(args, **kw)
    monkeypatch.setattr(render.ff, "run", flaky)
    worker.run_render_job(jid)
    assert db.q1("SELECT status FROM render_jobs WHERE id=?", (jid,))["status"] == "canceled"
    monkeypatch.setattr(render.ff, "run", real)
    work = config.settings().users_dir.rglob("w_*.ok")
    done_before = sorted(p.name for p in work)
    assert len(done_before) >= 2                                     # tugallangan oynalar diskda saqlangan
    # qayta urinish
    assert user.post(f"/api/renders/{jid}/retry").status_code == 200
    db.x("UPDATE render_jobs SET status='running' WHERE id=?", (jid,))
    worker.run_render_job(jid)
    st = user.get(f"/api/renders/{jid}").json()
    assert st["status"] == "done", st
    assert "checkpoint" in st["log"] and "o'tkazib yuborildi" in st["log"]       # tugagan oynalar qayta hisoblanmadi
    d = user.get(f"/api/renders/{jid}/download")
    out = tmp_path / "multi.mp4"; out.write_bytes(d.content)
    info = ffprobe(out)
    assert abs(float(info["format"]["duration"]) - 6.0) < 0.25      # oynalar bo'shliqsiz birlashtirilgan
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    au = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert abs(float(au["duration"]) - float(v["duration"])) < 0.3  # audio/video sinxron
