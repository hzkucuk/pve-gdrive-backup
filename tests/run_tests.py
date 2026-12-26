#!/usr/bin/env python3
"""
pve-gdrive-backup test paketi.

  python3 tests/run_tests.py            # hepsi
  python3 tests/run_tests.py retention  # ada gore filtrele
  python3 tests/run_tests.py -v         # ayrintili

Gercek Drive'a veya gercek bir Proxmox'a dokunmaz: rclone ve pgrep sahte
surumlerle degistirilir (tests/mock/). Her test kendi gecici dizininde calisir.
"""
import os, re, sys, json, time, fcntl, shutil, tempfile, subprocess, importlib.util, base64, urllib.request, urllib.error, urllib.parse
import pathlib

os.environ.setdefault("PVE_GDRIVE_QUIET", "1")   # log satirlari test ciktisini bogmasin
KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(KOK, "tests", "mock")
BETIK = os.path.join(KOK, "pve_gdrive.py")
AYRINTILI = "-v" in sys.argv
SUZGEC = [x for x in sys.argv[1:] if not x.startswith("-")]

TESTLER = []
def test(ad, grup="genel"):
    def sar(fn):
        TESTLER.append((grup, ad, fn)); return fn
    return sar

class Ortam:
    """Izole calisma dizini + sahte rclone + taze modul kopyasi."""
    def __init__(self, **cfg_ek):
        self.dizin = tempfile.mkdtemp(prefix="pgd-test-")
        self.dump = os.path.join(self.dizin, "dump"); os.makedirs(self.dump)
        self.db = os.path.join(self.dizin, "drive.json")
        self.cfg_yolu = os.path.join(self.dizin, "test.conf")
        cfg = {
            "log_file": os.path.join(self.dizin, "t.log"),
            "state_file": os.path.join(self.dizin, "state.json"),
            "ui_bind": "127.0.0.1", "ui_port": 0, "ui_user": "admin", "ui_pass": "sifre123",
            "browse_roots": [self.dizin], "captcha_enabled": False,
            "plans": [],
        }
        cfg.update(cfg_ek)
        self.yaz_cfg(cfg)
    def yaz_cfg(self, cfg):
        with open(self.cfg_yolu, "w") as f: json.dump(cfg, f, indent=1)
    def oku_cfg(self):
        with open(self.cfg_yolu) as f: return json.load(f)
    def plan(self, **ek):
        p = {"id": "p1", "name": "Test", "src_dir": self.dump, "remote": "gdrive:hedef",
             "keep_days": 3, "keep_count": 2, "drive_trash_days": 1, "min_age_min": 0,
             "wait_for_vzdump": False, "notify_success": False, "notify_failure": False,
             "weekly_report": False, "bwlimit": "off"}
        p.update(ek)
        c = self.oku_cfg(); c["plans"] = [p]; self.yaz_cfg(c)
        return p
    def dosya(self, ad, boyut=1024, yas_sn=7200):
        yol = os.path.join(self.dump, ad)
        with open(yol, "wb") as f: f.write(b"x" * boyut)
        t = time.time() - yas_sn
        os.utime(yol, (t, t))
        return yol
    def vzdump_seti(self, misafir, gun_once, uzanti="vma.zst"):
        """gun_once gun ONCESINE ait bir set uretir.

        Sabit tarih kullanmak testi kirilgan yapiyordu: gun sinirinin tam saatine
        denk gelen bir set, testin kostugu saate gore icerde veya disarida
        kaliyordu. Yarim gun kaydirarak sinira denk gelme ihtimali kaldirilir."""
        from datetime import datetime, timedelta
        t = datetime.now() - timedelta(days=gun_once, hours=12)
        return self.dosya(f"vzdump-{misafir}-{t:%Y_%m_%d-%H_%M_%S}.{uzanti}")
    def sunucu(self):
        """Gercek HTTP sunucusunu rastgele portta baslatir.

        Oturum/captcha yerine api_token kullanilir: testin konusu tasima
        katmani, giris akisi degil. temizle() sunucuyu kapatir."""
        import threading as _t
        G = self.modul()
        c = self.oku_cfg()
        c["api_token"] = "test-token-123"
        c["allow_networks"] = []            # 127.0.0.1 gecebilsin
        self.yaz_cfg(c); G.cfg(force=True)
        srv = G.ThreadingHTTPServer(("127.0.0.1", 0), G.H)
        srv.daemon_threads = True
        _t.Thread(target=srv.serve_forever, daemon=True).start()
        self._srv = srv
        taban = f"http://127.0.0.1:{srv.server_address[1]}"

        class Istemci:
            G = None                 # sunucunun kullandigi modul ornegi (bkz. modul())
            def istek(_s, yol, akis=False, zaman=5, yontem=None, govde=None):
                r = urllib.request.Request(
                    taban + yol,
                    data=(govde.encode() if isinstance(govde, str) else govde),
                    method=yontem,
                    headers={"Authorization": "Bearer test-token-123",
                             "Content-Type": "application/json"})
                return urllib.request.urlopen(r, timeout=zaman)
        # modul() her cagrida taze kopya uretiyor; sunucu ile test ayni ornegi
        # kullanmazsa OLAY nesneleri farkli olur ve olaylar bulusmaz.
        Istemci.G = G
        return Istemci()

    def modul(self):
        os.environ["PVE_GDRIVE_CONF"] = self.cfg_yolu
        os.environ["MOCK_DB"] = self.db
        os.environ["PATH"] = MOCK + os.pathsep + os.environ.get("PATH", "")
        sp = importlib.util.spec_from_file_location("pgd_" + str(id(self)), BETIK)
        m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
        return m
    def drive_ekle(self, ad, boyut=1000, remote="gdrive:hedef"):
        """Sahte Drive'a hazir dosya koyar: silme/saklama testleri bir sey bulsun."""
        try:
            with open(self.db) as f: d = json.load(f)
        except Exception: d = {}
        d.setdefault("files", {}); d.setdefault("remotes", {"gdrive": "drive"})
        d["files"][f"{remote}/{ad}"] = {"remote": remote, "size": boyut,
                                        "mtime": int(time.time()), "trashed": False}
        with open(self.db, "w") as f: json.dump(d, f)

    def drive_hedef(self, remote, copte=False):
        """Belirli bir hedefteki dosyalar. drive() remote onekini atiyor;
        coklu hedef testinde iki hedefteki ayni adli dosyalar karisiyordu ve
        'birincilde silinme oldu mu' kontrolu bosa calisiyordu."""
        try:
            with open(self.db) as f: d = json.load(f)
        except Exception: return []
        # "|cop" eki: ayni adla yeniden yuklenen dosyanin copteki eski kopyasi (bkz. mock)
        return sorted(k[len(remote) + 1:].split("|cop")[0] for k, v in d.get("files", {}).items()
                      if k.startswith(remote + "/") and bool(v.get("trashed")) == copte)

    def yukleme_sayisi(self, ad, remote="gdrive:hedef"):
        """Mock'un bu dosyayi kac kez yukledigi (bkz. tests/mock/rclone, yukleme_sayaci)."""
        try:
            with open(self.db) as f: return json.load(f).get("yukleme_sayaci", {}).get(f"{remote}/{ad}", 0)
        except Exception: return 0

    def drive(self, copte=False):
        try:
            with open(self.db) as f: d = json.load(f)
        except Exception: return []
        return sorted(k.split("/")[-1].split("|cop")[0] for k, v in d.get("files", {}).items()
                      if bool(v.get("trashed")) == copte)
    def yamala(self, nesne, ad, yeni):
        """Surec genelindeki bir seyi gecici olarak degistirir; temizle() geri koyar.

        smtplib/urllib gibi moduller tum test kosumunda TEK nesnedir. Elle
        yamalayip geri koymayi unutan test, hatasini sonraki teste devrediyordu
        ve sebebi bulmak zor oluyordu. Artik geri koymak yapinin isi."""
        self._yamalar = getattr(self, "_yamalar", [])
        self._yamalar.append((nesne, ad, getattr(nesne, ad)))
        setattr(nesne, ad, yeni)

    def ana_betik(self, icerik="# betik\n", ad="betik.py"):
        """sys.modules["__main__"] gecici bir betige baglanir; temizle() geri koyar.

        Elle yapildiginda iki test bunu geri koymayi unutmustu. sys.modules
        SUREC GENELI oldugu icin sonraki testler silinmis bir gecici dosyayi
        okumaya calisiyor ve 'betik okunamadi' diye patliyordu -- hatanin
        sebebi bambaska bir testte duruyordu. Geri koymak artik yapinin isi."""
        import sys as _s
        yol = os.path.join(self.dizin, ad)
        if icerik is not None:
            with open(yol, "w") as f: f.write(icerik)
        self._eski_ana = getattr(self, "_eski_ana", _s.modules.get("__main__"))
        class _Ana: __file__ = yol
        _s.modules["__main__"] = _Ana
        return yol

    def temizle(self):
        if hasattr(self, "_eski_ana"):
            import sys as _s
            _s.modules["__main__"] = self._eski_ana
            del self._eski_ana
        for nesne, ad, eski in reversed(getattr(self, "_yamalar", [])):
            try: setattr(nesne, ad, eski)
            except Exception: pass
        self._yamalar = []
        srv = getattr(self, "_srv", None)
        if srv:
            srv.shutdown(); srv.server_close(); self._srv = None
        shutil.rmtree(self.dizin, ignore_errors=True)

def esit(a, b, mesaj=""):
    if a != b: raise AssertionError(f"{mesaj}\n    beklenen: {b!r}\n    gelen   : {a!r}")
def dogru(k, mesaj=""):
    if not k: raise AssertionError(mesaj or "kosul saglanmadi")

# ============================ RETENTION ============================
@test("gun siniri ve adet tabani birlikte dogru set secer", "retention")
def t_retention():
    o = Ortam()
    try:
        for g in range(0, 7):     # bugunden 6 gun oncesine
            o.vzdump_seti("qemu-100", g); o.vzdump_seti("lxc-201", g, "tar.zst")
        p = o.plan(keep_days=3, keep_count=2)
        G = o.modul()
        ok, n = G.do_copy(G.get_plan("p1"))
        dogru(ok, "kopyalama basarisiz")
        esit(len(o.drive()), 14, "yuklenen dosya sayisi")
        G.do_prune(G.get_plan("p1"))
        kalan = o.drive()
        esit(len(kalan), 6, "3 gun + 2 set tabani sonrasi kalan")
        from datetime import datetime, timedelta
        for g in range(0, 3):
            t = datetime.now() - timedelta(days=g, hours=12)
            dogru(any(f"{t:%Y_%m_%d}" in k for k in kalan), f"{g} gun oncesi kalmali")
        esit(len(o.drive(copte=True)), 8, "cope giden")
    finally: o.temizle()

@test("keep_days=0 olsa bile adet tabani korur", "retention")
def t_taban():
    o = Ortam()
    try:
        for g in range(0, 5): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=0, keep_count=2)
        G = o.modul()
        G.do_copy(G.get_plan("p1")); G.do_prune(G.get_plan("p1"))
        esit(len(o.drive()), 2, "misafir basina 2 set korunmali")
    finally: o.temizle()

# ============================ GUVENLIK ============================
@test("yukleme basarisizsa hicbir sey silinmez", "guvenlik")
def t_hatada_silme_yok():
    o = Ortam()
    try:
        for g in range(0, 7): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=3, keep_count=1)
        G = o.modul()
        G.do_run("p1", "test")
        once = o.drive()
        os.environ["MOCK_FAIL"] = "copy"
        try: G.do_run("p1", "test")
        finally: os.environ.pop("MOCK_FAIL", None)
        esit(o.drive(), once, "hatali kosuda Drive icerigi degismemeli")
    finally: o.temizle()

@test("retention izin kurali tum kombinasyonlarda dogru", "guvenlik")
def t_retention_kurali():
    """Projenin en onemli guvenlik kurali dogrudan sinaniyor:
    yukleme basarisiz VEYA Drive listelenemiyorsa hicbir sey silinmez."""
    o = Ortam()
    try:
        o.plan(); G = o.modul(); p = G.get_plan("p1")
        # (kopyalama_ok, listeleme_ok, prune_on_failure) -> retention calissin mi
        beklenen = {
            (True,  True,  False): True,    # normal durum
            (True,  True,  True):  True,
            (False, True,  False): False,   # yukleme hatasi -> ASLA silme
            (False, True,  True):  True,    # kullanici bilerek acmis
            (True,  False, False): False,   # Drive listelenemedi -> silme
            (True,  False, True):  False,   # zorlansa bile liste yoksa silme
            (False, False, False): False,
            (False, False, True):  False,
        }
        for (ok, listed, zorla), bekle in beklenen.items():
            p["prune_on_failure"] = zorla
            sonuc, _ = G._retention_calissin_mi(p, ok, listed, "p1")
            esit(sonuc, bekle, f"kopya={ok} liste={listed} zorla={zorla}")
    finally: o.temizle()

@test("cop listelenemezse takip kaydi dusurulmez", "guvenlik")
def t_cop_listeleme_hatasi():
    o = Ortam()
    try:
        for g in range(0, 4): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=1, keep_count=1, drive_trash_days=0)
        G = o.modul()
        G.do_copy(G.get_plan("p1")); G.do_prune(G.get_plan("p1"))
        izlenen = len(G.pstate(G.read_state(), "p1").get("drive_trash", []))
        dogru(izlenen > 0, "once cope tasinmis olmali")
        os.environ["MOCK_FAIL"] = "lstrash"
        try: n = G.do_purge_trash(G.get_plan("p1"))
        finally: os.environ.pop("MOCK_FAIL", None)
        esit(n, 0, "listeleme hatasinda silme raporlanmamali")
        esit(len(G.pstate(G.read_state(), "p1").get("drive_trash", [])), izlenen,
             "takip kayitlari korunmali")
    finally: o.temizle()

@test("cop suresi dolmadan kalici silinmez, dolunca silinir", "guvenlik")
def t_cop_suresi():
    o = Ortam()
    try:
        for g in range(0, 4): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=1, keep_count=1, drive_trash_days=2)
        G = o.modul()
        G.do_copy(G.get_plan("p1")); G.do_prune(G.get_plan("p1"))
        esit(G.do_purge_trash(G.get_plan("p1")), 0, "sure dolmadan silinmemeli")
        st = G.read_state()
        for e in st["plans"]["p1"]["drive_trash"]: e["trashed_at"] = int(time.time()) - 3 * 86400
        G.write_state(st)
        dogru(G.do_purge_trash(G.get_plan("p1")) > 0, "sure dolunca silinmeli")
        esit(o.drive(copte=True), [], "cop bosalmali")
    finally: o.temizle()

# ============================ CAKISMA ============================
@test("vzdump calisirken tur atlanir", "cakisma")
def t_vzdump_bekleme():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan(wait_for_vzdump=True, vzdump_wait_min=0)
        G = o.modul()
        os.environ["MOCK_VZDUMP"] = "1"
        try: G.do_run("p1", "test")
        finally: os.environ.pop("MOCK_VZDUMP", None)
        esit(G.pstate(G.read_state(), "p1")["status"], "atlandi", "durum atlandi olmali")
        esit(o.drive(), [], "hicbir sey yuklenmemeli")
    finally: o.temizle()

@test("bayat gecici dosya plani bloklamaz", "cakisma")
def t_bayat_dat():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.dosya("vzdump-qemu-100-2026_08_02-03_00_00.vma.zst.dat", yas_sn=7200)
        o.plan(wait_for_vzdump=True, vzdump_wait_min=0, min_age_min=10)
        G = o.modul()
        p = G.get_plan("p1")
        esit(G.active_writes(p), [], "2 saat once dokunulan .dat aktif sayilmamali")
        dogru(G.wait_for_vzdump(p), "plan bloklanmamali")
    finally: o.temizle()

@test("taze gecici dosya varken beklenir", "cakisma")
def t_taze_dat():
    o = Ortam()
    try:
        o.dosya("vzdump-qemu-100-2026_08_02-03_00_00.vma.zst.dat", yas_sn=5)
        o.plan(wait_for_vzdump=True, vzdump_wait_min=0, min_age_min=10)
        G = o.modul()
        p = G.get_plan("p1")
        esit(len(G.active_writes(p)), 1, "taze .dat aktif yazim sayilmali")
        dogru(not G.wait_for_vzdump(p), "tur atlanmali")
    finally: o.temizle()

# ============================ ZAMANLAMA ============================
@test("vakti gelmeyen calismaz, gelen bir kez calisir", "zamanlama")
def t_zamanlama():
    from datetime import datetime, timedelta
    o = Ortam()
    try:
        o.plan(); G = o.modul()
        p = G.get_plan("p1"); simdi = datetime(2026, 8, 8, 10, 0, 0)
        p["run_at"] = "12:00"
        dogru(not G.is_due(p, {}, simdi), "saat gelmeden calismamali")
        p["run_at"] = "09:00"
        dogru(G.is_due(p, {}, simdi), "saat gectiginde calismali")
        dogru(not G.is_due(p, {"last_run": "2026-08-08 09:30:00"}, simdi),
              "ayni slot icin ikinci kez calismamali")
        p["enabled"] = False
        dogru(not G.is_due(p, {}, simdi), "kapali plan calismamali")
        p["enabled"] = True; p["weekdays"] = [(simdi.isoweekday() % 7) + 1]
        dogru(not G.is_due(p, {}, simdi), "yanlis gunde calismamali")
    finally: o.temizle()

@test("haftalik rapor dogru gun ve saatte tetiklenir", "zamanlama")
def t_rapor_zamani():
    from datetime import datetime
    o = Ortam()
    try:
        o.plan(weekly_report=True, report_day=6, report_at="09:00")
        G = o.modul(); p = G.get_plan("p1")
        cmt = datetime(2026, 8, 8, 10, 0, 0)   # 2026-08-08 Cumartesi
        esit(cmt.isoweekday(), 6, "test tarihi cumartesi olmali")
        dogru(G.report_due(p, {}, cmt), "dogru gun ve saatte rapor gitmeli")
        dogru(not G.report_due(p, {"last_report": "2026-08-08 09:30:00"}, cmt),
              "ayni gun ikinci kez gitmemeli")
        dogru(not G.report_due(p, {}, datetime(2026, 8, 7, 10, 0, 0)), "yanlis gunde gitmemeli")
    finally: o.temizle()

# ============================ GOC ve AYAR ============================
@test("eski tek planli config plan listesine gocer", "config")
def t_goc():
    o = Ortam()
    try:
        o.yaz_cfg({"src_dir": "/var/lib/vz/dump", "remote": "gdrive:eski",
                   "keep_count": 7, "trash_grace_days": 2,
                   "log_file": os.path.join(o.dizin, "t.log"),
                   "state_file": os.path.join(o.dizin, "state.json")})
        G = o.modul(); planlar = G.cfg()["plans"]
        esit(len(planlar), 1, "tek plana donusmeli")
        esit(planlar[0]["remote"], "gdrive:eski")
        esit(planlar[0]["keep_count"], 7)
        esit(planlar[0]["drive_trash_days"], 2, "trash_grace_days tasinmali")
    finally: o.temizle()

@test("gecersiz degerler varsayilana duser", "config")
def t_normalize():
    o = Ortam()
    try:
        o.plan(run_at="99:99", keep_days="abc", drive_trash_days=-5, weekdays=[0, 3, 99])
        G = o.modul(); p = G.get_plan("p1")
        esit(p["run_at"], "03:00"); esit(p["keep_days"], 14)
        esit(p["drive_trash_days"], 0.0); esit(p["weekdays"], [3])
    finally: o.temizle()

# ============================ KAPASITE ============================
@test("kaynak analizi gunluk uretimi dogru olcer", "kapasite")
def t_analiz():
    o = Ortam()
    try:
        # 3 gunluk set, her gun ayni iki misafir
        for g in (1, 2, 3):
            o.dosya(f"vzdump-qemu-100-2026_08_{g:02d}-03_00_00.vma.zst", boyut=300_000)
            o.dosya(f"vzdump-lxc-201-2026_08_{g:02d}-03_20_00.tar.zst", boyut=100_000)
        o.dosya("alakasiz.txt", boyut=999)
        o.plan(); G = o.modul()
        a = G.kaynak_analiz(o.dump)
        dogru(a["ok"], "analiz basarili olmali")
        esit(a["set_sayisi"], 3, "3 farkli gun")
        esit(a["dosya"], 6, "alakasiz dosya sayilmamali")
        esit(a["toplam"], 1_200_000, "toplam boyut")
        esit(int(a["gunluk"]), 400_000, "gunluk ortalama = toplam / gun sayisi")
        esit(len(a["misafirler"]), 2, "iki misafir")
        esit(a["misafirler"][0]["ad"], "qemu-100", "en buyuk once")
        esit(a["misafirler"][0]["pay"], 75.0, "pay yuzdesi")
    finally: o.temizle()

@test("bos klasor ve gecersiz yol duzgun raporlanir", "kapasite")
def t_analiz_hata():
    o = Ortam()
    try:
        G = o.modul()
        dogru(not G.kaynak_analiz(o.dump)["ok"], "bos klasor ok=False dondurmeli")
        r = G.kaynak_analiz("/kesinlikle/olmayan/yol")
        dogru(not r["ok"] and "okunamadi" in r["hata"], "olmayan yol icin anlamli hata")
    finally: o.temizle()

@test("kota bilinmiyorsa 'sigmaz' denmez", "kapasite")
def t_kota_bilinmiyor():
    """Kota sorgusu basarisiz oldugunda 'sigmaz' raporlamak yanlis alarmdir;
    dogru cevap 'bilinmiyor'. (Gercek sunucuda 34 sn suren sorgu zaman asimina
    ugrayinca planlayici 215 GB'in 1.8 TB'ye sigmadigini soylemisti.)"""
    o = Ortam()
    try:
        G = o.modul()
        GB = 1024 ** 3
        analiz = {"ok": True, "gunluk": 50 * GB, "toplam": 200 * GB}
        # kota alinamadi
        for bos_kota in ({}, {"ok": False, "error": "zaman asimi"}, {"ok": None, "bekliyor": True}):
            pr = G.saklama_projeksiyon(analiz, bos_kota, 3, 1)
            esit(pr["sigar"], None, f"kota yokken sigar None olmali: {bos_kota}")
            esit(pr["kota_var"], False, "kota_var False olmali")
            dogru(pr["gereken"] > 0, "gereken alan yine de hesaplanmali")
        # kota varken normal calisir
        kota = {"ok": True, "total": 2000 * GB, "used": 200 * GB, "free": 1800 * GB}
        pr = G.saklama_projeksiyon(analiz, kota, 3, 1)
        esit(pr["sigar"], True, "200 GB, 1800 GB bosa sigar")
        esit(pr["kota_var"], True)
    finally: o.temizle()

@test("saklama projeksiyonu ve onerisi tutarli", "kapasite")
def t_projeksiyon():
    o = Ortam()
    try:
        G = o.modul()
        GB = 1024 ** 3
        analiz = {"ok": True, "gunluk": 50 * GB, "toplam": 200 * GB}
        kota = {"ok": True, "total": 2000 * GB, "used": 200 * GB, "free": 1800 * GB}
        pr = G.saklama_projeksiyon(analiz, kota, 10, 1)
        esit(pr["gereken"], 11 * 50 * GB, "10 gun + 1 gun cop = 11 gunluk yer")
        dogru(pr["sigar"], "550 GB, 1800 GB bosa sigar")
        dogru(not G.saklama_projeksiyon(analiz, kota, 60, 1)["sigar"], "60 gun sigmamali")
        # oneri: bos alanin %60'i = 1080 GB -> 1080/50 - 1 = 20.6 -> 20 gun
        esit(G.saklama_oneri(analiz, kota, 1, 60), 20, "oneri hesabi")
        dogru(G.saklama_oneri(analiz, kota, 1, 30) < G.saklama_oneri(analiz, kota, 1, 60),
              "daha dusuk pay daha kisa sure onerir")
    finally: o.temizle()

# ============================ AYRISTIRICILAR ============================
@test("rclone istatistik satiri dogru ayristirilir", "ayristirma")
def t_stats():
    o = Ortam()
    try:
        G = o.modul()
        r = G.parse_stats("2026/08/08 INFO  :   45.1 MiB / 114.4 MiB, 39%, 2.9 MiB/s, ETA 23s")
        dogru(r is not None, "gercek tek satirlik format eslesmeli (Transferred: oneki YOK)")
        esit(r["pct"], 39); esit(r["eta"], "23s")
        dogru(G.parse_stats("Transferred:  1.2 GiB / 10 GiB, 11%, 25 MiB/s, ETA 6m") is not None,
              "onekli format da eslesmeli")
        esit(G.parse_stats("INFO : Starting bandwidth limiter at 1Mi Byte/s"), None,
             "istatistik olmayan satir eslesmemeli")
    finally: o.temizle()

@test("bant genisligi degerleri ve cizelgesi dogrulanir", "ayristirma")
def t_bwlimit():
    o = Ortam()
    try:
        G = o.modul()
        for gecerli in ["30M", "off", "2.5M", "08:00,2M 19:00,off"]:
            dogru(G.bwlimit_gecerli(gecerli)[0], f"{gecerli} gecerli olmali")
        for hatali in ["abc", "08:00 2M", "25:00,1M"]:
            dogru(not G.bwlimit_gecerli(hatali)[0], f"{hatali} reddedilmeli")
        esit(G.bw_bytes("1M"), 1048576)
        esit(G.bwlimit_arg({"bwlimit": "30M", "bwlimit_schedule": "", "bwlimit_upload_only": True}),
             "30M:off", "yalniz-yukleme bicimi")
    finally: o.temizle()

@test("otomatik bant genisligi hedefi dogru hesaplanir", "ayristirma")
def t_bw_hedef():
    o = Ortam()
    try:
        G = o.modul()
        link, taban, tavan, pay = G.bw_bytes("100M"), G.bw_bytes("1M"), G.bw_bytes("30M"), 0.7
        def hedef(diger): return int(max(taban, min(tavan, link * pay - G.bw_bytes(diger))))
        esit(hedef("0"), tavan, "hat bosken tavan")
        esit(hedef("100M"), taban, "hat doluyken taban")
        dogru(taban < hedef("50M") < tavan, "ara degerde orantili")
    finally: o.temizle()

# ============================ BELLEK ============================
@test("rclone ciktisi bellekte sinirli tutulur", "bellek")
def t_akis():
    o = Ortam()
    try:
        G = o.modul()
        loud = os.path.join(o.dizin, "loud")
        with open(loud, "w") as f:
            f.write("#!/usr/bin/env python3\nfor i in range(50000): print('satir', i)\n")
        os.chmod(loud, 0o755)
        import subprocess as sp
        asil = sp.Popen
        sp.Popen = lambda args, **kw: asil([loud], **kw)
        try: rc, tail = G.rclone_stream(["copy", "a", "b"])
        finally: sp.Popen = asil
        esit(len(tail), 40, "yalnizca son 40 satir tutulmali")
        dogru("49999" in tail[-1], "son satir korunmali")
    finally: o.temizle()

@test("log dosyasi esikte dondurulur", "bellek")
def t_log_dondurme():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["log_max_mb"] = 0.02; c["log_keep"] = 2; o.yaz_cfg(c)
        G = o.modul()
        for i in range(2000): G.log("dolgu " + str(i) + " " * 30)
        import glob
        dosyalar = glob.glob(c["log_file"] + "*")
        dogru(len(dosyalar) <= 3, f"en fazla log_keep+1 dosya olmali, {len(dosyalar)} var")
        for d in dosyalar:
            dogru(os.path.getsize(d) < 0.05 * 1024 * 1024, f"{d} esigi asmis")
    finally: o.temizle()

@test("durum dosyasi satir siniri uygulanir", "bellek")
def t_state_siniri():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["snapshot_max_rows"] = 5; o.yaz_cfg(c)
        for g in range(0, 10): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=999, keep_count=99)
        G = o.modul()
        G.do_copy(G.get_plan("p1"))
        snap = G.update_snapshot(G.get_plan("p1"))
        esit(len(snap["backups"]), 5, "satirlar kirpilmali")
        esit(snap["totals"]["count"], 10, "toplam tam kalmali")
    finally: o.temizle()

# ============================ AG KISITLAMASI ============================
@test("izinli ag listesi dogru filtreler", "erisim")
def t_ag():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["allow_networks"] = ["10.212.134.0/24", "127.0.0.1/32"]; o.yaz_cfg(c)
        G = o.modul()
        for ip in ["10.212.134.200", "10.212.134.1", "127.0.0.1"]:
            dogru(G.ip_izinli(ip), f"{ip} izinli olmali")
        for ip in ["192.168.1.5", "10.212.135.1", "8.8.8.8"]:
            dogru(not G.ip_izinli(ip), f"{ip} reddedilmeli")
        c["allow_networks"] = []; o.yaz_cfg(c); G.cfg(force=True)
        dogru(G.ip_izinli("8.8.8.8"), "bos liste = kisitlama yok")
    finally: o.temizle()

@test("sunucunun yerel agi her zaman izinlidir", "erisim")
def t_lan_acik():
    """Kurulumu VPN'den yapip sonra yerel agdan girmek isteyen kullanici
    kendini disarida birakmasin diye yerel ag kurala dahildir."""
    o = Ortam()
    try:
        c = o.oku_cfg(); c["allow_networks"] = ["10.212.134.0/24"]; c["lan_hep_acik"] = True
        o.yaz_cfg(c)
        G = o.modul()
        import ipaddress
        G._LAN_ONBELLEK.update(zaman=time.time(),
                               aglar=[ipaddress.ip_network("192.168.2.0/24")])
        dogru(G.ip_izinli("10.212.134.5"), "VPN agi izinli")
        dogru(G.ip_izinli("192.168.2.77"), "yerel ag da izinli olmali")
        dogru(not G.ip_izinli("8.8.8.8"), "yabanci adres reddedilmeli")
        # loopback gercek host_lan_aglari() ciktisinda hep bulunur
        G._LAN_ONBELLEK.update(zaman=0, aglar=[])
        dogru(G.ip_izinli("127.0.0.1"), "loopback her zaman izinli olmali")
        c["lan_hep_acik"] = False; o.yaz_cfg(c); G.cfg(force=True)
        G._LAN_ONBELLEK.update(zaman=time.time(),
                               aglar=[ipaddress.ip_network("192.168.2.0/24")])
        dogru(not G.ip_izinli("192.168.2.77"), "kapatilinca yerel ag da reddedilmeli")
    finally: o.temizle()

@test("ag kurtarma komutu listeyi dogru yonetir", "erisim")
def t_ag_yonet():
    """Yanlis kisitlama yuzunden arayuze girilemez duruma dusuldugunde kurtarma yolu."""
    o = Ortam()
    try:
        c = o.oku_cfg(); c["allow_networks"] = ["10.0.0.0/24"]; o.yaz_cfg(c)
        G = o.modul()
        esit(G.aglari_yonet()["aglar"], ["10.0.0.0/24"], "mevcut liste")
        esit(G.aglari_yonet("ekle", "192.168.1.0/24")["aglar"],
             ["10.0.0.0/24", "192.168.1.0/24"], "ekleme")
        dogru(not G.aglari_yonet("ekle", "sacma")["ok"], "gecersiz ag reddedilmeli")
        esit(G.aglari_yonet("cikar", "10.0.0.0/24")["aglar"], ["192.168.1.0/24"], "cikarma")
        esit(G.aglari_yonet("ac")["aglar"], [], "kisitlamayi kaldirma")
        dogru(G.ip_izinli("8.8.8.8"), "kisitlama kalkinca herkes gecmeli")
    finally: o.temizle()

@test("sifre hash'lenir ve dogrulanir", "erisim")
def t_sifre():
    o = Ortam()
    try:
        G = o.modul()
        h = G.hash_pw("gizli")
        dogru(h.startswith("pbkdf2_sha256$"), "pbkdf2 bicimi")
        dogru(G.verify_pw("gizli", h), "dogru sifre gecmeli")
        dogru(not G.verify_pw("yanlis", h), "yanlis sifre gecmemeli")
        dogru(G.verify_pw("duz", "duz"), "eski duz metin sifre de calismali")
    finally: o.temizle()

@test("kaba kuvvet kilidi devreye girer ve suresi dolunca acilir", "erisim")
def t_kilit():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["login_max_attempts"] = 3; c["login_lockout_min"] = 0.02; o.yaz_cfg(c)
        G = o.modul(); ip = "1.2.3.4"
        for i in range(2):
            G.note_fail(ip); esit(G.locked_out(ip), 0, f"{i+1}. denemede kilit olmamali")
        G.note_fail(ip)
        dogru(G.locked_out(ip) > 0, "3. denemeden sonra kilitlenmeli")
        time.sleep(1.5)
        esit(G.locked_out(ip), 0, "sure dolunca acilmali")
    finally: o.temizle()

@test("beni hatirla oturum omrunu uzatir", "erisim")
def t_hatirla():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["remember_enabled"] = True; c["remember_days"] = 30
        c["session_absolute_h"] = 24; o.yaz_cfg(c)
        G = o.modul()
        t1 = G.new_session("admin", "1.2.3.4", kalici=False)
        t2 = G.new_session("admin", "1.2.3.4", kalici=True)
        kisa = G.SESSIONS[t1]["bitis"] - time.time()
        uzun = G.SESSIONS[t2]["bitis"] - time.time()
        dogru(23 * 3600 < kisa < 25 * 3600, f"normal oturum ~24 saat olmali, {kisa/3600:.1f}")
        dogru(29 * 86400 < uzun < 31 * 86400, f"hatirlanan oturum ~30 gun olmali, {uzun/86400:.1f}")
        # hatirlanan oturum hareketsizlik yuzunden dusmemeli
        G.SESSIONS[t2]["last"] = time.time() - 10 * 86400
        G.SESSIONS[t1]["last"] = time.time() - 10 * 86400
        G.gc_sessions()
        dogru(t2 in G.SESSIONS, "hatirlanan oturum hareketsizlikten dusmemeli")
        dogru(t1 not in G.SESSIONS, "normal oturum hareketsizlikten dusmeli")
    finally: o.temizle()

@test("captcha uretilir, tek kullanimliktir", "erisim")
def t_captcha():
    o = Ortam()
    try:
        G = o.modul()
        cid = G.new_captcha()
        svg = G.captcha_svg(cid)
        dogru(svg.startswith("<svg"), "SVG uretilmeli")
        kod = "".join(re.findall(r">([A-Z0-9])</text>", svg))
        esit(len(kod), 5, "5 karakter")
        dogru(G.check_captcha(cid, kod.lower()), "buyuk/kucuk harf duyarsiz olmali")
        dogru(not G.check_captcha(cid, kod), "ayni captcha ikinci kez kullanilamamali")
    finally: o.temizle()

# ============================ RAPOR ve MAIL ============================
@test("haftalik rapor beklenen bolumleri icerir", "rapor")
def t_rapor():
    o = Ortam()
    try:
        for g in range(0, 3): o.vzdump_seti("qemu-100", g); o.vzdump_seti("lxc-201", g, "tar.zst")
        o.plan(keep_days=99, keep_count=9, weekly_report=True)
        G = o.modul()
        G.do_copy(G.get_plan("p1"))
        G.put_pstate("p1", G.update_snapshot(G.get_plan("p1")))
        govde, uyari = G.build_report(G.get_plan("p1"))
        for bolum in ["HAFTALIK YEDEK RAPORU", "CALISMA", "DRIVE", "VM/CT BAZINDA", "UYARILAR"]:
            dogru(bolum in govde, f"'{bolum}' bolumu olmali")
        dogru("qemu-100" in govde and "lxc-201" in govde, "misafirler listelenmeli")
    finally: o.temizle()

@test("form acilisi tek basina 'degisti' saymaz", "arayuz")
def t_temiz_acilis():
    """Plan acilip hicbir sey degistirmeden kapatilinca uyari cikmamaliydi;
    bwAutoToggle() kosulsuz markDirty() cagirdigi ve openEditor onu formu
    kurarken kullandigi icin her acilis kirli sayiliyordu."""
    o = Ortam()
    try:
        G = o.modul()
        h = G.HTML
        # Gorunum uygulama ile damga birbirinden ayrilmis olmali
        dogru("function bwAutoUygula()" in h, "gorunum icin ayri fonksiyon olmali")
        dogru("bwAutoUygula();" in h, "openEditor damgasiz surumu cagirmali")
        # openEditor kurulum sirasinda damga birakmamali.
        # Olay isleyicisi ATAMALARI (oninput/onchange) mesru: onlar ancak
        # kullanici alana dokununca calisir. Onlari ayikla, kalanina bak.
        i = h.index("function openEditor(")
        govde = h[i:h.index("function validatePlan(", i)]
        kurulum = [ln for ln in govde.split("\n")
                   if "oninput" not in ln and "onchange" not in ln]
        kalan = [ln.strip() for ln in kurulum if "markDirty" in ln or "bwAutoToggle(" in ln]
        dogru(not kalan, f"openEditor kurulumunda damga birakan cagri: {kalan}")
        dogru("dirty = false" in govde, "acilista damga sifirlanmali")
        # Isleyiciler yine de bagli olmali, yoksa gercek degisiklik fark edilmez
        dogru(re.search(r"oninput = (markDirty|\(ev\) => \{ markDirty\(\))", govde),
              "alanlara isleyici baglanmali")
    finally: o.temizle()

@test("cikis dugmesi arayuzde var", "arayuz")
def t_cikis_dugmesi():
    """logout() fonksiyonu vardi ama hicbir yerden cagrilmiyordu: kullanici
    oturumu arayuzden kapatamiyordu."""
    o = Ortam()
    try:
        G = o.modul()
        h = G.HTML
        dogru('onclick="logout()"' in h, "cikis dugmesi olmali")
        dogru('id="kullanici"' in h, "oturum sahibi gosterilmeli")
        dogru("function kullaniciCiz()" in h, "kullanici adini yazan fonksiyon olmali")
        dogru("kullaniciCiz();" in h, "render sirasinda cagrilmali")
        # Kaydedilmemis degisiklik varken cikarken sormali
        i = h.index("async function logout(")
        dogru("dirty" in h[i:i + 400], "kirli formda cikis onay istemeli")
        # Canli akis paketi oturum alanlarini icermez; arayuz mevcudunu korumali
        dogru("user" not in G.public_status(),
              "public_status oturuma bagli alan icermemeli")
        # tsc tek satirlik if'i iki satira aciyor; bicime degil icerige bak
        for alan in ("user", "csrf"):
            dogru(f"y.{alan} = S.{alan}" in h,
                  f"akis guncellemesinde {alan} korunmali")
    finally: o.temizle()

@test("login sayfasi surum ve sunucu bilgisi gosterir", "arayuz")
def t_login_damga():
    """Sifreyi yazmadan once hangi surume ve hangi sunucuya girdigini,
    baglantinin sifreli olup olmadigini gormek gerekir."""
    o = Ortam()
    try:
        G = o.modul()
        dogru("{{SURUM}}" in G.LOGIN_HTML, "sablonda surum yeri olmali")
        for yer in ("{{SUNUCU}}", "{{TLS}}", "{{TLSSINIF}}", "{{TLSIPUCU}}"):
            dogru(yer in G.LOGIN_HTML, f"{yer} sablonda olmali")

        class SahteIsleyici:
            headers = {}
            path = "/"
            def _send(_s, kod, ctype, govde, extra=None): _s.govde = govde
        h = SahteIsleyici()
        G.H._login_page(h)
        g = h.govde
        # Damga kartin ALTINDA olmali. body flex; yon verilmezse form ile damga
        # yan yana dizilir ve damga kartin sagina kacar (ekran goruntusuyle
        # bildirildi). Kural CSS'te olmali, gozle degil testle korunsun.
        import re as _re
        kural = _re.search(r"body\{[^}]*\}", g)
        dogru(kural and "flex-direction:column" in kural.group(0),
              "giris sayfasi tek sutun olmali, yoksa damga kartin yanina kacar")
        dogru(G.SURUM in g, f"surum sayfada gorunmeli: {G.SURUM}")
        dogru(os.uname().nodename in g, "sunucu adi gorunmeli")
        dogru("HTTP" in g, "baglanti durumu gorunmeli")
        for kalan in ("{{SURUM}}", "{{SUNUCU}}", "{{TLS}}", "{{TLSSINIF}}", "{{TLSIPUCU}}"):
            dogru(kalan not in g, f"{kalan} degistirilmeden kalmis")
        # TLS kapaliyken uyari, acikken guvenli rozet
        dogru("kapali" in g and "⚠" in g, "TLS kapaliyken uyari gostermeli")
        G.TLS_AKTIF = True
        h2 = SahteIsleyici(); G.H._login_page(h2)
        dogru("acik" in h2.govde and "🔒" in h2.govde, "TLS acikken guvenli rozet")
    finally: o.temizle()

@test("hesap eklenmediyse 'eklendi' denmez", "izleme")
def t_remote_dogrulama():
    """rclone rc=0 dondugu halde hesabin yazilmadigi bir durum yasandi:
    log 'eklendi' dedi, hesap yoktu ve bu ancak saatler sonra fark edildi.
    Cikis kodu kanit degil; dosyadan geri okunmali."""
    o = Ortam()
    try:
        G = o.modul()
        G.RCLONE_CONF = os.path.join(o.dizin, "rclone.conf")
        G.remote_quota = lambda n, tmo=None: {"ok": False, "error": "test"}
        # rclone hep basarili donsun; asil soru dosyaya yazilip yazilmadigi
        G.rclone = lambda a, timeout=None: (0, "", "")
        yazildi = []
        # remote_create once "zaten var mi" diye bakar, sonra dogrulama icin
        # tekrar okur: ilk cagri bos, sonrakiler yazilanlari donsun
        G.rclone_remotes = lambda force=False: list(yazildi)

        r = G.remote_create("HAYALET", '{"access_token":"x"}')
        dogru(not r["ok"], f"yazilmayan hesap basarili sayilmamali: {r}")
        dogru("gorunmuyor" in r["msg"], f"sebep net olmali: {r['msg']}")

        # Simdi rclone gercekten yazsin
        def yazan(a, timeout=None):
            if a[:2] == ["config", "create"]: yazildi.append({"name": a[2], "type": "drive"})
            return (0, "", "")
        G.rclone = yazan
        r = G.remote_create("GERCEK", '{"access_token":"x"}')
        dogru(r["ok"], f"yazilan hesap basarili olmali: {r}")
        # Ayni adi tekrar eklemeye calisirsa reddedilmeli
        dogru(not G.remote_create("GERCEK", '{"access_token":"x"}')["ok"],
              "ayni ad iki kez eklenememeli")
    finally: o.temizle()

@test("rclone.conf degisiklikten once yedeklenir", "izleme")
def t_rclone_conf_yedek():
    o = Ortam()
    try:
        G = o.modul()
        import os as _o
        G.RCLONE_CONF = _o.path.join(o.dizin, "rclone.conf")   # /var/lib altina yazma
        open(G.RCLONE_CONF, "w").write("[gdrive]\ntype = drive\n")
        y = G.rclone_conf_yedekle("deneme")
        dogru(y and _o.path.exists(y), f"yedek olusmali: {y}")
        dogru("[gdrive]" in open(y).read(), "yedek icerigi dogru olmali")
        esit(oct(_o.stat(y).st_mode)[-3:], "600", "yedek 600 olmali")
        d = _o.path.dirname(y)
        esit(oct(_o.stat(d).st_mode)[-3:], "700", "yedek dizini 700 olmali")
        # dosya yoksa sessizce gecmeli, patlamasin
        _o.remove(G.RCLONE_CONF)
        esit(G.rclone_conf_yedekle("yok"), "", "config yoksa yedek de yok")
    finally: o.temizle()

@test("OAuth jetonu dunyaya okunabilir yerde durmaz", "guvenlik")
def t_auth_jeton_izni():
    """Jeton dosyasi /tmp altindaydi: dunyaya okunabilir olusuyordu ve /tmp
    dunyaya yazilabilir oldugu icin onceden yerlestirilmis bir sembolik
    baglanti root'a baska dosyaya yazdirabilirdi."""
    o = Ortam()
    try:
        G = o.modul()
        yol = G.auth_out_yolu()
        dogru(not yol.startswith("/tmp/"), f"jeton /tmp altinda olmamali: {yol}")
        f = G.auth_out_ac(); f.write("test"); f.close()
        esit(oct(os.stat(yol).st_mode)[-3:], "600", "yalnizca root okuyabilmeli")
        # Ikinci acilis eskisini temizleyip yeniden olusturmali
        f = G.auth_out_ac(); f.write("x"); f.close()
        esit(open(yol).read(), "x", "yeniden acilista icerik sifirlanmali")
        esit(oct(os.stat(yol).st_mode)[-3:], "600", "izin korunmali")
        # Onceden yerlestirilmis sembolik baglanti root'a BASKA dosyaya
        # yazdirmamali. Mekanizmayi degil sonucu olc: kurban dosya bozulmasin.
        kurban = os.path.join(o.dizin, "kurban")
        open(kurban, "w").write("dokunma")
        os.remove(yol); os.symlink(kurban, yol)
        f = G.auth_out_ac(); f.write("JETON"); f.close()
        esit(open(kurban).read(), "dokunma", "baglantinin hedefine yazilmamali")
        dogru(not os.path.islink(yol), "baglanti duz dosyayla degistirilmeli")
        esit(open(yol).read(), "JETON", "jeton kendi dosyasina yazilmali")
        esit(oct(os.stat(yol).st_mode)[-3:], "600", "yeni dosya da 600 olmali")
    finally: o.temizle()

@test("guncelleme yedekleri baskasina okunmaz", "guvenlik")
def t_yedek_izinleri():
    """Yedek dizininde config kopyalari var: UI sifre hash'i ve SMTP
    parolalari duz metin. Varsayilan umask ile 0755 olusuyordu."""
    o = Ortam()
    try:
        G = o.modul()
        d = G.yedek_dizini()
        esit(oct(os.stat(d).st_mode)[-3:], "700", "yedek dizini yalnizca root'a acik olmali")
    finally: o.temizle()

@test("guncelleme sembolik baglantinin uzerine yazmaz", "guvenlik")
def t_betik_yolu_symlink():
    """Kisa ad gercek dosyaya sembolik baglanti. Yol cozulmezse os.replace
    baglantiyi duz dosyayla degistirir; systemd hala eski hedefi calistirir
    ve guncelleme 'kuruldu' der ama hicbir sey degismez."""
    o = Ortam()
    try:
        G = o.modul()
        gercek = os.path.join(o.dizin, "gercek.py")
        open(gercek, "w").write("# gercek\n")
        bag = os.path.join(o.dizin, "kisa-ad")
        os.symlink(gercek, bag)
        o.ana_betik(icerik=None, ad="kisa-ad")
        esit(G.betik_yolu(), os.path.realpath(gercek),
             "sembolik baglanti cozulup gercek dosya donmeli")
    finally: o.temizle()

@test("telegram mesaji dogru bicimde ve jeton sizmadan gider", "telegram")
def t_telegram():
    o = Ortam()
    try:
        G = o.modul()
        # Jeton bicimli bir dizi KAYNAKTA DURMASIN: GitHub'in sir tarayicisi
        # bicime bakip uyari uretiyor (2026-08-08'de tam bu oldu, sahte jeton
        # icin "Telegram Bot Token" alarmi acildi). Parcadan kurulur; RE_TG_TOKEN
        # ile eslesir ama hicbir gercek jetona benzemez.
        JETON = "0" * 9 + ":" + "x" * 35
        c = G.cfg(); c["telegram_enabled"] = True; c["telegram_token"] = JETON
        c["telegram_chat_id"] = "555"; G.save_cfg(c)

        cagri = {}
        class Yanit:
            def read(_s): return b'{"ok":true}'
            def __enter__(_s): return _s
            def __exit__(_s, *a): return False
        def sahte(istek, timeout=None):
            cagri["url"] = istek.full_url
            cagri["veri"] = istek.data.decode()
            return Yanit()
        o.yamala(G.urllib.request, "urlopen", sahte)

        dogru(G.tg_gonder("merhaba"), "mesaj gitmeli")
        dogru(cagri["url"].endswith("/sendMessage"), f"uc yanlis: {cagri['url']}")
        dogru(JETON in cagri["url"], "jeton URL'de olmali (Bot API boyle)")
        dogru("chat_id=555" in cagri["veri"], "sohbet id gonderilmeli")

        # Kapaliyken hicbir sey gitmemeli
        cagri.clear()
        c = G.cfg(); c["telegram_enabled"] = False; G.save_cfg(c)
        dogru(not G.tg_gonder("olmaz"), "kapaliyken gonderilmemeli")
        dogru(not cagri, "kapaliyken istek bile atilmamali")

        # Plan bazinda kapatma
        c = G.cfg(); c["telegram_enabled"] = True; G.save_cfg(c)
        dogru(not G.tg_gonder("x", {"telegram": False}), "plan kapattiysa gitmemeli")
        dogru(G.tg_gonder("x", {"telegram": True, "telegram_chat_id": "999"}),
              "plan kendi sohbetine yazabilmeli")
        dogru("chat_id=999" in cagri["veri"], "planin sohbeti kullanilmali")

        # Birden fazla sunucu ayni sohbete yaziyorsa hangisi oldugu belli olmali
        cagri.clear()
        o.yamala(G.urllib.request, "urlopen", sahte)
        G.tg_gonder(G.tg_metin("Yedek", ["x"], "basarili"))
        dogru(os.uname().nodename in cagri["veri"] or
              G.urllib.parse.quote(os.uname().nodename) in cagri["veri"],
              "sunucu adi mesajda olmali")
        c = G.cfg(); c["telegram_etiket"] = "ofis"; G.save_cfg(c)
        cagri.clear(); G.tg_gonder(G.tg_metin("Yedek", ["x"], "basarili"))
        dogru("ofis" in cagri["veri"], "etiket verilmisse o kullanilmali")

        # Mesaj siniri
        dogru(len(G.tg_kisalt("x" * 9000)) <= 3910, "uzun mesaj kirpilmali")
        dogru("…" in G.tg_kisalt("x" * 9000), "kirpma isareti olmali")

        # Jeton HICBIR YERDE disari cikmamali
        dogru(JETON not in json.dumps(G.public_status()), "durum API'sinde jeton olmamali")
        dogru(G.public_status()["telegram_jeton_var"] is True, "yalnizca 'var mi' bildirilmeli")
        dogru(JETON not in json.dumps(G.disa_aktar(True)), "disa aktarimda jeton olmamali")
        # Hata mesajinda da maskelenmeli
        def patla(istek, timeout=None): raise RuntimeError(f"baglanti hatasi {JETON} reddedildi")
        o.yamala(G.urllib.request, "urlopen", patla)
        G.tg_gonder("x")
        gunluk = open(G.cfg()["log_file"]).read()
        dogru(JETON not in gunluk, "jeton LOGA yazilmamali")
        dogru("<jeton>" in gunluk, "jeton maskelenerek yazilmali")
    finally: o.temizle()

@test("telegram jetonu ayar kaydinda korunur", "telegram")
def t_telegram_jeton_korunur():
    """Arayuz jetonu geri gostermez; bos gonderdiginde mevcut jeton
    SILINMEMELI, yoksa her ayar kaydinda bildirim bozulurdu."""
    o = Ortam()
    try:
        G = o.modul()
        # Jeton bicimli bir dizi KAYNAKTA DURMASIN: GitHub'in sir tarayicisi
        # bicime bakip uyari uretiyor (2026-08-08'de tam bu oldu, sahte jeton
        # icin "Telegram Bot Token" alarmi acildi). Parcadan kurulur; RE_TG_TOKEN
        # ile eslesir ama hicbir gercek jetona benzemez.
        JETON = "0" * 9 + ":" + "x" * 35
        c = G.cfg(); c["telegram_token"] = JETON; G.save_cfg(c)
        G.save_settings({"telegram_enabled": True, "telegram_chat_id": "42"})
        esit(G.cfg(force=True)["telegram_token"], JETON, "bos gonderimde jeton korunmali")
        esit(G.cfg()["telegram_chat_id"], "42", "sohbet guncellenmeli")
        r = G.save_settings({"telegram_token": "bozuk-jeton"})
        dogru(not r["ok"], "gecersiz jeton reddedilmeli")
        esit(G.cfg(force=True)["telegram_token"], JETON, "reddedilince eski jeton kalmali")
    finally: o.temizle()

@test("betik degisirse fark edilir", "guvenlik")
def t_butunluk():
    """Dosya izinleri yalnizca root'a acik, ama root olan degistirebilir.
    Ikinci katman: ozet saklanir ve her tick'te karsilastirilir."""
    o = Ortam()
    try:
        G = o.modul()
        sahte = o.ana_betik("# ilk hal\n")

        esit(G.butunluk_kontrol()[0], "referans-yok", "once referans olmamali")
        dogru(G.butunluk_sabitle("test")["ok"], "referans alinmali")
        esit(G.butunluk_kontrol()[0], "iyi", "degismeden iyi olmali")

        open(sahte, "a").write("# birisi ekledi\n")     # betik degisti
        d, m2 = G.butunluk_kontrol()
        esit(d, "DEGISTI", "degisiklik yakalanmali")
        dogru("INCELE" in m2 or "incele" in m2.lower(), f"mesaj uyarici olmali: {m2}")
        esit(G.public_status()["saglik"]["butunluk"], "DEGISTI", "durum API'si bildirmeli")

        # Bildirim yalnizca BIR KEZ: her tick'te mail yagmasin
        yakalanan = []
        o.yamala(G, "send_mail", lambda *a, **k: yakalanan.append(1) or True)
        c = G.cfg(); c["failure_mail_to"] = "a@b.c"; G.save_cfg(c)
        G.butunluk_izle(); G.butunluk_izle(); G.butunluk_izle()
        esit(len(yakalanan), 1, f"tek bildirim olmali, {len(yakalanan)} gitti")

        # Mesru guncellemeden sonra referans yenilenince alarm susmali
        G.butunluk_sabitle("guncelleme")
        esit(G.butunluk_kontrol()[0], "iyi", "referans yenilenince temiz olmali")

        # Ilk calismada referans kendiliginden alinmali
        G.put_state_root({"betik_sha256": "", "betik_sha_bildirilen": ""})
        G.butunluk_izle()
        esit(G.butunluk_kontrol()[0], "iyi", "ilk calismada referans alinmali")
    finally: o.temizle()

@test("guncelleme adresi keyfi bir sunucuya cevrilemez", "guvenlik")
def t_guncelleme_adresi():
    """Guncelleme, indirdigi dosyayi ROOT olarak calisan betigin uzerine yazar.
    Adres serbest birakilirsa arayuze giren biri kendi sunucusunu gosterip
    root kod calistirir. Sema ve host kisitli olmali."""
    o = Ortam()
    try:
        G = o.modul()
        iyi = "https://raw.githubusercontent.com/hzkucuk/pve-gdrive-backup/main/pve_gdrive.py"
        dogru(G.guncelleme_adresi_gecerli(iyi)[0], "resmi adres kabul edilmeli")
        for kotu, neden in (
            ("http://raw.githubusercontent.com/x.py", "sifresiz http"),
            ("https://saldirgan.example/evil.py", "izinsiz host"),
            ("file:///tmp/evil.py", "yerel dosya"),
            ("ftp://ornek.com/x.py", "baska sema"),
            ("", "bos"),
            ("https://raw.githubusercontent.com.saldirgan.net/x.py", "benzer host"),
        ):
            ok, sebep = G.guncelleme_adresi_gecerli(kotu)
            dogru(not ok, f"reddedilmeliydi ({neden}): {kotu}")
            dogru(sebep, "sebep bildirilmeli")
        # Indirme de reddetmeli, yalnizca ayar kaydi degil
        c = G.cfg(); c["update_url"] = "https://saldirgan.example/evil.py"; G.save_cfg(c)
        ham, uzak, hata = G.guncelleme_indir()
        dogru(ham is None and "izinli" in hata, f"indirme reddedilmeliydi: {hata}")
        # Ayarlardan degistirmek de reddedilmeli
        c = G.cfg(); c["update_url"] = iyi; G.save_cfg(c)
        r = G.save_settings({"update_url": "https://saldirgan.example/evil.py"})
        dogru(not r["ok"], f"ayar kaydi reddedilmeliydi: {r}")
        esit(G.cfg(force=True)["update_url"], iyi, "adres degismemis olmali")
        # Kullanici kendi hostunu bilerek eklerse calismali (parametrik kalsin)
        c = G.cfg(); c["update_izinli_hostlar"] = ["kendi-sunucum.local"]; G.save_cfg(c)
        dogru(G.guncelleme_adresi_gecerli("https://kendi-sunucum.local/x.py")[0],
              "acikca izin verilen host kabul edilmeli")
    finally: o.temizle()

@test("guncelleme kaynagi bayat onbellek vermeyen adres", "guvenlik")
def t_update_kaynak():
    """raw.githubusercontent ~5 dakika onbelleklenir; olculdu: release varligi
    1.7.1 verirken raw hala 1.6.2 donuyordu. Guncelleme yeni surumu gormeden
    'zaten guncel' diyordu."""
    o = Ortam()
    try:
        G = o.modul()
        vars_url = G.GLOBAL_DEFAULTS["update_url"]
        dogru("releases" in vars_url and "raw.githubusercontent" not in vars_url,
              f"varsayilan release varligi olmali: {vars_url}")
        dogru(G.guncelleme_adresi_gecerli(vars_url)[0],
              "varsayilan adres izinli host listesinden gecmeli")
        # Eski varsayilan tasinmali
        c = G.cfg(); c["update_url"] = G.ESKI_UPDATE_URL; G.save_cfg(c)
        C = G.cfg(force=True)
        dogru(G.update_url_tasi(C), "eski varsayilan tasinmali")
        esit(C["update_url"], vars_url, "yeni varsayilana gecmeli")
        # Kullanicinin kendi adresine DOKUNULMAMALI
        ozel = "https://github.com/baskasi/depo/releases/latest/download/pve_gdrive.py"
        C2 = {"update_url": ozel}
        dogru(not G.update_url_tasi(C2), "ozel adres tasinmamali")
        esit(C2["update_url"], ozel, "ozel adres korunmali")
    finally: o.temizle()

@test("guncelleme ozeti sabitlenebilir", "guvenlik")
def t_guncelleme_ozet():
    o = Ortam()
    try:
        G = o.modul()
        sahte_kaynak = ('SURUM = "9.9.9"\n' + "def do_run(pid):\n    pass\n" + "# " + "x" * 20000)
        beklenen = __import__("hashlib").sha256(sahte_kaynak.encode()).hexdigest()

        class SahteYanit:
            def read(_s): return sahte_kaynak.encode()
            def __enter__(_s): return _s
            def __exit__(_s, *a): return False
        # urllib SUREC GENELINDE tek nesnedir; yamayi geri koymazsan sonraki
        # testlere sizar (SSE testleri gercek HTTP kullaniyor ve patlamisti).
        o.yamala(G.urllib.request, "urlopen", lambda *a, **k: SahteYanit())

        c = G.cfg(); c["update_sha256"] = beklenen; G.save_cfg(c)
        ham, uzak, hata = G.guncelleme_indir()
        esit(hata, "", f"dogru ozet kabul edilmeli: {hata}")
        esit(uzak, "9.9.9", "surum okunmali")

        c = G.cfg(); c["update_sha256"] = "0" * 64; G.save_cfg(c)
        ham, uzak, hata = G.guncelleme_indir()
        dogru(ham is None and "eslesmiyor" in hata, f"yanlis ozet reddedilmeli: {hata}")

        # Gecersiz uzunlukta ozet ayara yazilmamali
        dogru(not G.save_settings({"update_sha256": "abc"})["ok"], "kisa ozet reddedilmeli")
    finally: o.temizle()

@test("zamanlayici gecikmesi fark edilir", "izleme")
def t_tick_sagligi():
    """Timer durursa hicbir yedek alinmaz ve tek belirtisi 'sonraki calisma'nin
    gecmiste kalmasidir. Damga eskirse arayuz ve rapor uyarmali."""
    o = Ortam()
    try:
        G = o.modul()
        d, m2 = G.tick_sagligi()
        esit(d, "bilinmiyor", "hic tick yokken bilinmiyor olmali")
        dogru(m2, "sebep yazilmali")
        G.tick_damgasi_yaz()
        esit(G.tick_sagligi()[0], "iyi", "taze damga iyi olmali")
        dogru(G.tick_yasi_dk() < 1, "yas kucuk olmali")
        # damgayi geriye al
        G.put_state_root({"last_tick_epoch": int(time.time()) - 3600})
        d, m2 = G.tick_sagligi()
        esit(d, "gecikmis", "bir saatlik damga gecikmis sayilmali")
        dogru("60" in m2, f"kac dakika gectigi yazmali: {m2}")
        c = G.cfg(); c["tick_uyari_dk"] = 120; G.save_cfg(c)
        esit(G.tick_sagligi()[0], "iyi", "esik yukselince iyi olmali")
    finally: o.temizle()

@test("uzun yukleme zamanlayici durmus sayilmaz", "izleme")
def t_tick_suruyor():
    """Tur surerken damga eskir ama alarm verilmemeli; tur olurse alarm donmeli."""
    o = Ortam()
    try:
        G = o.modul(); o.plan(); G.load_cfg()
        o.yamala(G, "LOCK_DIR", o.dizin)
        def eskit(): G.put_state_root({"last_tick_epoch": int(time.time()) - 3 * 3600})
        gorulen = {}
        def uzun_tur():
            eskit()
            gorulen["ic"] = G.tick_sagligi()
            # Arayuz ayri surectir: ayni soruyu disaridan da sor
            r = subprocess.run([sys.executable, "-c",
                "import fcntl,sys\nf=open(sys.argv[1])\n"
                "try: fcntl.flock(f, fcntl.LOCK_SH|fcntl.LOCK_NB); print('bos')\n"
                "except BlockingIOError: print('dolu')", G.tick_kilit_yolu()],
                capture_output=True, text=True)
            gorulen["dis"] = r.stdout.strip()
            gorulen["rapor"] = str(G.build_report(G.get_plan("p1")))
            return []
        o.yamala(G, "_tick_turu", uzun_tur)
        G.do_tick()
        esit(gorulen["ic"][0], "iyi", "tur surerken gecikmis denmemeli")
        dogru("180" in gorulen["ic"][1], f"sure yazmali: {gorulen['ic'][1]}")
        esit(gorulen["dis"], "dolu", "kilit baska surecten de gorunmeli")
        dogru("duruyor olabilir" not in gorulen["rapor"], "raporda yanlis alarm olmamali")
        dogru("yedekleme calisiyor" in gorulen["rapor"], "raporda turun surdugu yazmali")
        esit(G.tick_sagligi(), ("iyi", ""), "tur bitince damga taze olmali")
        eskit()
        esit(G.tick_sagligi()[0], "gecikmis", "tur yokken eski damga hala alarm vermeli")
        dogru(not G.tick_suruyor(), "bosta kilit gorunmemeli")
    finally: o.temizle()

@test("tick her calismada damga birakir", "izleme")
def t_tick_damga():
    o = Ortam()
    try:
        o.plan(run_at="23:59")          # bugun calismasin, sadece damga birakilsin
        G = o.modul()
        dogru(G.tick_yasi_dk() is None, "baslangicta damga yok")
        G.do_tick()
        dogru(G.tick_yasi_dk() is not None, "tick damga birakmali")
        dogru(G.read_state().get("last_tick"), "okunabilir zaman damgasi da olmali")
        esit(G.public_status()["saglik"]["tick"], "iyi", "durum API'si sagligi bildirmeli")
    finally: o.temizle()

@test("birim hatasi maili gunlukle birlikte gider", "izleme")
def t_birim_bildir():
    o = Ortam()
    try:
        o.plan(mail_to="yonetici@ornek.com")
        G = o.modul()
        yakalanan = {}
        class SahteSMTP:
            def __init__(self, *a, **k): pass
            def starttls(self): pass
            def login(self, *a): pass
            def send_message(self, m): yakalanan["m"] = m
            def quit(self): pass
        o.yamala(G.smtplib, "SMTP", SahteSMTP)
        c = G.cfg()
        c["smtp_profiles"] = [{"id": "s1", "name": "t", "host": "h", "port": 25,
                               "security": "none", "user": "", "pass": "", "from": "a@b.c"}]
        c["plans"][0]["smtp_profile"] = "s1"
        G.save_cfg(c)
        esit(G.birim_bildir("pve-gdrive-ui.service"), 0, "bildirim basarili olmali")
        m2 = yakalanan["m"]
        esit(m2["To"], "yonetici@ornek.com", "alici plandan alinmali")
        dogru("pve-gdrive-ui.service" in m2["Subject"], f"konu birimi icermeli: {m2['Subject']}")
        govde = m2.get_body(("plain",)).get_content()
        for parca in ("SYSTEMD DURUMU", "SON GUNLUK", "UYARILAR"):
            dogru(parca in govde, f"'{parca}' bolumu olmali")
        # kapatilinca susmali
        c = G.cfg(); c["failure_mail"] = False; G.save_cfg(c)
        yakalanan.clear()
        esit(G.birim_bildir("pve-gdrive-ui.service"), 1, "kapaliyken basarisiz donmeli")
        dogru("m" not in yakalanan, "kapaliyken mail gitmemeli")
    finally: o.temizle()

@test("kurulum betigi tum birimleri ve dizinleri kapsar", "kurulum")
def t_kurulum_kapsam():
    """Yeni bir systemd birimi ya da dizin eklendiginde kurulum betigini
    guncellemeyi unutmak kolay: ilk sunucuda calisir, ikinciye kurunca
    eksik cikar."""
    ik = open(os.path.join(KOK, "install.sh")).read()
    # Depodaki her birim kurulum tarafindan kopyalanabiliyor mu (glob ile)
    import fnmatch as _fn
    globlar = re.findall(r'systemd/(pve-gdrive-[^\s"]+)', ik)
    dogru(globlar, "install.sh systemd birimlerini kopyalamali")
    for birim in os.listdir(os.path.join(KOK, "systemd")):
        dogru(any(_fn.fnmatch(birim, g) for g in globlar),
              f"'{birim}' kurulum tarafindan kopyalanmiyor (globlar: {globlar})")
    # Durum dizini yalnizca root'a acik olmali: jeton, oturum, config yedegi var
    dogru("chmod 700 /var/lib/pve-gdrive" in ik, "durum dizini 700 yapilmali")
    dogru("chmod 600" in ik or "0o600" in ik, "config 600 olmali")
    # Kisa ad
    dogru("ln -sfn /usr/local/bin/pve_gdrive.py /usr/local/bin/pve-gdrive" in ik,
          "kisa ad baglantisi kurulmali")
    # Servisler etkinlestiriliyor
    for birim in ("pve-gdrive-ui.service", "pve-gdrive-tick.timer"):
        dogru(f"enable --now {birim}" in ik, f"{birim} etkinlestirilmeli")
    # Sablon birim ENABLE EDILMEMELI (OnFailure ile cagrilir)
    dogru("enable --now pve-gdrive-bildir" not in ik, "sablon birim enable edilmemeli")

@test("bakim islemleri arayuzden yapilabiliyor", "arayuz")
def t_bakim_arayuzu():
    """CLI'da olan her sey arayuzde de olmali: ayar tasima, Proxmox linki,
    oturum yonetimi."""
    o = Ortam()
    try:
        G = o.modul()
        h = G.HTML
        for parca in ("ayarIndir", "ayarYukle", "s-dosya", "pveLink", "pveLinkDurum",
                      "oturumlariYukle", "oturumKapat", "s-oturumlar", "s-pvelink"):
            dogru(parca in h, f"'{parca}' arayuzde bulunmali")
        # Sunucu uclari da var mi
        kaynak = open(BETIK).read()
        for uc in ("/api/disa-aktar", "/api/ice-aktar", "/api/proxmox-link",
                   "/api/oturumlar", "/api/oturum/kapat"):
            dogru(f'"{uc}"' in kaynak, f"{uc} ucu tanimli olmali")
        # Sirlar varsayilan olarak disari cikmamali
        d = G.disa_aktar()
        dogru(not d.get("_sirlar_dahil"), "varsayilan disa aktarim sirsiz olmali")
        dogru(all(not x.get("pass") for x in d.get("smtp_profiles", [])),
              "SMTP sifreleri varsayilan olarak cikmamali")
        dogru("ui_pass" not in (d.get("ayarlar") or {}), "arayuz sifresi asla cikmamali")
    finally: o.temizle()

def _boru_ve_tty_ile_kos(betik, saniye=6):
    """Betigi 'curl | bash' gibi BORUDAN calistirir ve surece bir KONTROL
    TERMINALI de verir. Proxmox web konsolunun kosulu tam budur; ssh -T'de
    /dev/tty acilmadigi icin bu yol hic denenmiyordu ve kirikligi kacmisti.
    (cikti, 'bitti'|'ZAMAN ASIMI') doner."""
    import pty, fcntl, termios
    usta, kole = pty.openpty()
    r, w = os.pipe()
    os.write(w, betik.encode()); os.close(w)
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            fcntl.ioctl(kole, termios.TIOCSCTTY, 0)
            os.dup2(r, 0); os.dup2(kole, 1); os.dup2(kole, 2)
            os.close(usta)
            os.execvp("bash", ["bash"])
        except Exception:
            os._exit(127)
    os.close(kole); os.close(r)
    cikti = b""; basla = time.time(); os.set_blocking(usta, False)
    sonuc = "ZAMAN ASIMI"
    while time.time() - basla < saniye:
        try: parca = os.read(usta, 4096)
        except BlockingIOError: parca = b""
        except OSError: break
        if parca: cikti += parca
        else: time.sleep(0.05)
        if os.waitpid(pid, os.WNOHANG)[0]: sonuc = "bitti"; break
    if sonuc != "bitti":
        try: os.kill(pid, 9); os.waitpid(pid, 0)
        except Exception: pass
    os.close(usta)
    return cikti.decode("utf-8", "replace"), sonuc

@test("cozulmus havuzda 'olustur' onerisi tekrar cikmaz", "depolar")
def t_havuz_cozuldu():
    """Kullanici ZFS havuzunda yedek alanini olusturmustu; arayuz yine
    'Yedek alani olustur' dugmesi gosteriyordu. Is bitmisken oneri gurultu."""
    o = Ortam()
    try:
        G = o.modul()
        mp = os.path.join(o.dizin, "HAVUZ", "yedek"); os.makedirs(mp)
        cfgd = os.path.join(o.dizin, "pve"); os.makedirs(cfgd, exist_ok=True)
        sahte = os.path.join(cfgd, "storage.cfg")
        import builtins
        asil = builtins.open
        def sahte_open(yol, *a, **k):
            if yol == "/etc/pve/storage.cfg": yol = sahte
            return asil(yol, *a, **k)
        o.yamala(builtins, "open", sahte_open)
        o.yamala(G, "zfs_havuzlari",
                 lambda: [{"ad": "HAVUZ", "yol": os.path.join(o.dizin, "HAVUZ")},
                          {"ad": "HAVUZ/yedek", "yol": mp}])
        G._ZFS_MP_ONBELLEK.update(zaman=0, veri=None)

        # 1) Havuz var, uzerinde yedek deposu YOK -> oneri cikmali
        asil(sahte, "w").write("zfspool: HAVUZ\n\tpool HAVUZ\n\tcontent images\n")
        d = {x["name"]: x for x in G.pve_storages()}
        esit(d["HAVUZ"]["duzeltme"], "dataset", "cozulmemisken oneri cikmali")
        dogru(not d["HAVUZ"].get("cozuldu"), "cozuldu isareti olmamali")

        # 2) Ayni havuzda yedek alan dizin deposu VAR -> oneri cikmamali
        G._ZFS_MP_ONBELLEK.update(zaman=0, veri=None)
        asil(sahte, "w").write("zfspool: HAVUZ\n\tpool HAVUZ\n\tcontent images\n\n"
                               "dir: havuz-yedek\n\tpath " + mp + "\n\tcontent backup\n")
        d = {x["name"]: x for x in G.pve_storages()}
        esit(d["HAVUZ"]["duzeltme"], "", "is bitmisken oneri cikmamali")
        esit(d["HAVUZ"]["cozuldu"], "havuz-yedek", "hangi deponun cozdugu yazilmali")
        dogru("zaten" in d["HAVUZ"]["neden"], f"sebep guncellenmeli: {d['HAVUZ']['neden']}")
        dogru(d["havuz-yedek"]["yedek_alabilir"], "olusturulan depo kullanilabilir olmali")

        # 3) BASKA havuzdaki depo bu havuzu cozmus sayilmamali
        G._ZFS_MP_ONBELLEK.update(zaman=0, veri=None)
        baska = os.path.join(o.dizin, "BASKA"); os.makedirs(baska, exist_ok=True)
        o.yamala(G, "zfs_havuzlari",
                 lambda: [{"ad": "HAVUZ", "yol": os.path.join(o.dizin, "HAVUZ")},
                          {"ad": "BASKA", "yol": baska}])
        asil(sahte, "w").write("zfspool: HAVUZ\n\tpool HAVUZ\n\tcontent images\n\n"
                               "dir: baska-yedek\n\tpath " + baska + "\n\tcontent backup\n")
        d = {x["name"]: x for x in G.pve_storages()}
        esit(d["HAVUZ"]["duzeltme"], "dataset", "baska havuzdaki depo bunu cozmez")
    finally: o.temizle()

@test("gozat kokleri ortamdan turer", "depolar")
def t_gezinti_kokleri():
    """ZFS havuzu /USB_4T_R1 gibi KOKTE bagli oldugunda sabit kok listesinin
    hicbirinin altina dusmuyor; kullanici olusturdugu yedek klasorunu
    gozattan bulamiyordu."""
    o = Ortam()
    try:
        G = o.modul()
        zfs_yol = os.path.join(o.dizin, "USB_4T_R1", "yedek")
        depo_yol = os.path.join(o.dizin, "depo2")
        os.makedirs(zfs_yol); os.makedirs(depo_yol)
        c = o.oku_cfg(); c["browse_roots"] = [o.dump]; o.yaz_cfg(c); G.cfg(force=True)
        o.yamala(G, "pve_storages", lambda hepsi=True: [{"kok_yol": depo_yol}])
        o.yamala(G, "zfs_havuzlari", lambda: [{"ad": "USB_4T_R1/yedek", "yol": zfs_yol}])
        k = G.gezinti_kokleri()
        dogru(o.dump in k, "ayardaki kok korunmali")
        dogru(depo_yol in k, f"depo yolu eklenmeli: {k}")
        dogru(zfs_yol in k, f"ZFS baglama noktasi eklenmeli: {k}")
        # Artik oraya gezinilebilmeli
        r = G.browse(zfs_yol)
        esit(r["path"], zfs_yol, "ZFS klasorune girilebilmeli")
        dogru(not r.get("error"), r.get("error"))
        # Kapsanan yol tekrar eklenmemeli
        o.yamala(G, "zfs_havuzlari", lambda: [{"ad": "x", "yol": os.path.join(o.dump, "alt")}])
        os.makedirs(os.path.join(o.dump, "alt"), exist_ok=True)
        dogru(len([x for x in G.gezinti_kokleri() if x.startswith(o.dump)]) == 1,
              "zaten kapsanan yol tekrar eklenmemeli")
        # Kok disina cikilamamali (guvenlik korunuyor mu)
        dis = G.browse("/etc")
        dogru(dis["path"] != "/etc", "koklerin disina cikilmamali")
    finally: o.temizle()

@test("proxmox linki iki not alanina da yazilir", "depolar")
def t_proxmox_link():
    """Proxmox'ta iki ayri Notes var: Datacenter (/cluster/options) ve
    Node (/nodes/<ad>/config). Yalnizca birine yazilinca kullanici otekine
    bakip 'eklenmemis' saniyordu."""
    o = Ortam()
    try:
        G = o.modul()
        o.yamala(G.shutil, "which", lambda x: "/usr/bin/" + x)
        yazilan = []
        def sahte(cmd, **k):
            class R: returncode = 0; stderr = ""; stdout = '{"description":""}'
            if cmd[1] == "set": yazilan.append((cmd[2], cmd[4]))
            return R()
        o.yamala(G.subprocess, "run", sahte)
        r = G.proxmox_link_yaz(True)
        dogru(r["ok"], r["msg"])
        uclar = [u for u, _ in yazilan]
        dogru(any(u == "/cluster/options" for u in uclar), f"Datacenter'a yazilmali: {uclar}")
        dogru(any(u.startswith("/nodes/") for u in uclar), f"Node'a da yazilmali: {uclar}")
        for _, metin in yazilan:
            dogru(G.PVE_LINK_IM in metin, "isaretleyici konmali (sonra temizlemek icin)")
            dogru("Google Drive Yedek" in metin, "link metni olmali")
        # Kaldirma ikisinden de silmeli
        yazilan.clear()
        G.proxmox_link_yaz(False)
        esit(len(yazilan), 2, "iki uctan da kaldirilmali")
        for _, metin in yazilan:
            dogru(G.PVE_LINK_IM not in metin, "link temizlenmeli")
    finally: o.temizle()

@test("yedek alamayan depo SEBEBIYLE listelenir", "depolar")
def t_depo_kesfi():
    """ZFS havuzu olan sunucuda kaynak listesi bos kaliyordu: pve_storages()
    'path' anahtari olmayan ve 'backup' icermeyen her depoyu sessizce
    atiyordu. Kullanici neden secemedigini anlamiyordu."""
    o = Ortam()
    try:
        G = o.modul()
        cfgd = os.path.join(o.dizin, "pve"); os.makedirs(cfgd, exist_ok=True)
        yedek_dizin = os.path.join(o.dizin, "depo"); os.makedirs(yedek_dizin + "/dump")
        sahte = os.path.join(cfgd, "storage.cfg")
        open(sahte, "w").write(
            "zfspool: USB_4T_R1\n\tpool USB_4T_R1\n\tcontent images,rootdir\n\n"
            "dir: local\n\tpath " + yedek_dizin + "\n\tcontent backup,iso\n\n"
            "lvmthin: local-lvm\n\tcontent images,rootdir\n\n"
            "dir: arsiv\n\tpath /tmp\n\tcontent iso\n")
        # pve_storages sabit yolu okuyor; gecici olarak yonlendir
        asil_open = open
        def sahte_open(yol, *a, **k):
            if yol == "/etc/pve/storage.cfg": yol = sahte
            return asil_open(yol, *a, **k)
        import builtins
        o.yamala(builtins, "open", sahte_open)
        d = {x["name"]: x for x in G.pve_storages()}
        o.temizle_yama = None

        esit(len(d), 4, f"HEPSI listelenmeli: {list(d)}")
        dogru(d["local"]["yedek_alabilir"], "dir+backup yedek alabilmeli")
        dogru(not d["USB_4T_R1"]["yedek_alabilir"], "zfspool yedek alamaz")
        dogru("ZFS" in d["USB_4T_R1"]["neden"], f"sebep aciklanmali: {d['USB_4T_R1']['neden']}")
        esit(d["USB_4T_R1"]["duzeltme"], "dataset", "cozum onerilmeli")
        esit(d["USB_4T_R1"]["pool"], "USB_4T_R1", "havuz adi tasinmali")
        dogru(not d["local-lvm"]["yedek_alabilir"], "lvmthin yedek alamaz")
        dogru(d["local-lvm"]["neden"], "lvmthin icin de sebep olmali")
        # dir ama backup icerigi yok -> duzeltilebilir
        dogru(not d["arsiv"]["yedek_alabilir"], "backup icerigi yoksa alamaz")
        esit(d["arsiv"]["duzeltme"], "icerik", "icerik eklenerek duzeltilebilmeli")
        dogru("backup" in d["arsiv"]["neden"], "sebep icerigi isaret etmeli")
        # Yedek alabilende yol analizi de olmali
        dogru(d["local"].get("analiz"), "kullanilabilir depoda analiz olmali")

        # 'backup' isaretli HER depo listelenmeli - dump/ klasoru henuz
        # olmasa bile. Proxmox onu ilk yedekte olusturur; elemek yanlis olur.
        bos_depo = os.path.join(o.dizin, "yenidepo"); os.makedirs(bos_depo)
        open(sahte, "a").write("\ndir: yeni\n\tpath " + bos_depo + "\n\tcontent backup\n")
        d2 = {x["name"]: x for x in G.pve_storages()}
        dogru("yeni" in d2, "dump klasoru olmayan backup deposu da listelenmeli")
        dogru(d2["yeni"]["yedek_alabilir"], "dump/ yoksa da kullanilabilir sayilmali")
        dogru(d2["yeni"]["dump_yok"], "dump klasorunun olmadigi belirtilmeli")
        dogru(d2["yeni"].get("analiz"), "kok yol analiz edilmeli")

        # Baska duguме kisitli depo kullanilabilir gorunmemeli
        open(sahte, "a").write("\ndir: baska-dugum\n\tpath " + bos_depo
                               + "\n\tcontent backup\n\tnodes pve-uzak\n")
        d3 = {x["name"]: x for x in G.pve_storages()}
        dogru("baska-dugum" in d3, "kisitli depo da gorunmeli")
        dogru(not d3["baska-dugum"]["yedek_alabilir"], "bu dugumde kullanilamaz")
        dogru("dugum" in d3["baska-dugum"]["neden"], "sebep dugum kisiti olmali")
    finally: o.temizle()

@test("kaynak klasor analizi ortami dogru okur", "depolar")
def t_yol_analiz():
    o = Ortam()
    try:
        G = o.modul()
        a = G.yol_analiz(o.dump)
        dogru(a["var"] and a["yazilabilir"], "var olan klasor yazilabilir olmali")
        if os.path.exists("/proc/mounts"):
            dogru(a["fstype"], "Linux'ta dosya sistemi tipi okunmali")
        dogru(a["toplam"] > 0 and a["bos"] >= 0, "alan bilgisi olmali")
        esit(a["uyarilar"], [], f"saglikli klasorde uyari olmamali: {a['uyarilar']}")
        y = G.yol_analiz(os.path.join(o.dizin, "boyle-bir-yer-yok"))
        dogru(not y["var"], "olmayan klasor isaretlenmeli")
        dogru(any("yok" in u for u in y["uyarilar"]), "sebep yazilmali")
        # Kok dosya sistemindeki bir yol uyarmali
        if os.path.exists("/proc/mounts"):
            k = G.yol_analiz("/")
            dogru(k["kok_uzerinde"], "kok tespit edilmeli")
            dogru(any("KOK" in u or "kok" in u.lower() for u in k["uyarilar"]),
                  f"kok diski doldurma uyarisi olmali: {k['uyarilar']}")
    finally: o.temizle()

@test("depo duzeltme mevcut icerigi korur", "depolar")
def t_depo_duzelt():
    """Icerik listesine backup EKLENIR; digerleri silinirse VM diskleri
    o depoda gorunmez olur - yikici bir hata."""
    o = Ortam()
    try:
        G = o.modul()
        cagri = {}
        o.yamala(G.shutil, "which", lambda x: "/usr/sbin/" + x)
        o.yamala(G, "pve_storages", lambda hepsi=True: [
            {"name": "arsiv", "type": "dir", "content": "iso,vztmpl",
             "yedek_alabilir": False, "duzeltme": "icerik", "pool": None}])
        def sahte_run(cmd, **k):
            cagri["cmd"] = cmd
            class R: returncode = 0; stdout = ""; stderr = ""
            return R()
        o.yamala(G.subprocess, "run", sahte_run)
        r = G.depo_duzelt("arsiv", "icerik")
        dogru(r["ok"], r["msg"])
        icerik = cagri["cmd"][cagri["cmd"].index("--content") + 1]
        for k in ("iso", "vztmpl", "backup"):
            dogru(k in icerik, f"'{k}' korunmali/eklenmeli: {icerik}")
        dogru(not G.depo_duzelt("yok-boyle", "icerik")["ok"], "olmayan depo reddedilmeli")
    finally: o.temizle()

@test("transcript yedegi BASKA projelerin oturumlarini da aliyor", "kurulum")
def t_transcript_yabanci_oturumlar():
    """Claude Code oturumlari calisma dizinine gore klasorleniyor, ama is her
    zaman bu klasorden yapilmiyor: 2026-08-09'da 1.9.0'in tamami (kod, test,
    commit, dagitim) baska bir projenin oturumunda yazildi. Yedekleme betigi
    yalnizca bu projenin klasorune baktigi icin o kayit -- rclone filtre
    tuzaginin olculdugu kayit -- yedeklenmiyordu.

    Yanlis eslesmeye de dikkat: yalnizca proje ADI gecen bir sohbet degil, repo
    YOLU gecen oturum alinmali."""
    o = Ortam()
    try:
        kok = os.path.join(o.dizin, "projeler")
        sys.path.insert(0, os.path.join(KOK, "tools"))
        import transcript_oturumlar as tos
        kendi = tos.proje_slug(pathlib.Path(KOK))

        os.makedirs(os.path.join(kok, kendi))
        os.makedirs(os.path.join(kok, "-Users-x-baska"))
        os.makedirs(os.path.join(kok, "-Users-x-ilgisiz"))
        def yaz(yol, icerik):
            with open(yol, "w", encoding="utf-8") as f: f.write(icerik)
        yaz(os.path.join(kok, kendi, "kendi.jsonl"), '{"a":1}\n')
        # Yabanci ama bu repoda calismis: repo YOLU geciyor
        yaz(os.path.join(kok, "-Users-x-baska", "yabanci.jsonl"),
            '{"cwd":"' + KOK + '"}\n')
        # Yalnizca proje ADINI anan sohbet: alinmamali
        yaz(os.path.join(kok, "-Users-x-ilgisiz", "laf.jsonl"),
            '{"metin":"pve-gdrive-backup diye bir sey duydum"}\n')

        eski = os.environ.get("PGD_PROJELER_KOK")
        os.environ["PGD_PROJELER_KOK"] = kok
        try:
            bulunan = {(pr, os.path.basename(y)) for pr, y in tos.oturumlar(pathlib.Path(KOK))}
            dogru((kendi, "kendi.jsonl") in bulunan, f"kendi oturumu alinmali: {bulunan}")
            dogru(("-Users-x-baska", "yabanci.jsonl") in bulunan,
                  f"repoya dokunmus yabanci oturum alinmali: {bulunan}")
            dogru(not any(p == "-Users-x-ilgisiz" for p, _ in bulunan),
                  f"yalnizca adi anan sohbet ALINMAMALI: {bulunan}")

            # Betigin kendisi: gercekten kopyaliyor mu, nereye, hangi izinle?
            hedef = os.path.join(o.dizin, "yedek")
            ort = dict(os.environ, PGD_PROJELER_KOK=kok, PGD_TRANSCRIPT_HEDEF=hedef)
            r = subprocess.run(["bash", os.path.join(KOK, "tools", "transcript-yedekle.sh")],
                               capture_output=True, text=True, env=ort, timeout=120)
            dogru(r.returncode == 0, f"yedekleme betigi hata verdi: {r.stderr[:300]}")
            k_yol = os.path.join(hedef, "kendi.jsonl")
            y_yol = os.path.join(hedef, "baska-projeler", "-Users-x-baska", "yabanci.jsonl")
            dogru(os.path.exists(k_yol), "kendi oturumu kopyalanmadi")
            dogru(os.path.exists(y_yol), f"yabanci oturum kopyalanmadi: {r.stdout[-300:]}")
            dogru(not os.path.exists(os.path.join(hedef, "baska-projeler", "-Users-x-ilgisiz")),
                  "ilgisiz proje kopyalanmamaliydi")
            for yol in (k_yol, y_yol):
                dogru(os.stat(yol).st_mode & 0o077 == 0,
                      f"ham sohbet baskasina acik: {oct(os.stat(yol).st_mode)}")
        finally:
            if eski is None: os.environ.pop("PGD_PROJELER_KOK", None)
            else: os.environ["PGD_PROJELER_KOK"] = eski
    finally: o.temizle()

@test("iki transcript araci AYNI oturum listesini kullaniyor", "kurulum")
def t_transcript_tek_liste():
    """Yedekleme ile gorsel cikarma ayri listeler kullanirsa biri gelisir, oteki
    geride kalir: gorseller yedeklenmemis bir oturumdan cikar ya da tersi."""
    yed = open(os.path.join(KOK, "tools", "transcript-yedekle.sh")).read()
    gor = open(os.path.join(KOK, "tools", "transcript-gorselleri.py")).read()
    dogru("transcript_oturumlar.py" in yed, "yedekleme betigi ortak listeyi kullanmali")
    dogru("import transcript_oturumlar" in gor, "gorsel araci ortak listeyi kullanmali")
    dogru("projects/-Users-" not in yed,
          "yedekleme betigi oturum klasorunu artik sabit yazmamali")
    dogru("def project_dir" not in gor,
          "gorsel aracinda kendi klasor bulma kopyasi kalmamali")

@test("temiz kurulumun urettigi config urunun semasina uyuyor", "kurulum")
def t_kurulum_conf_semasi():
    """Kurulum betigi ile urun ayri ayri yasiyor ve sessizce ayrisabilirler:
    betik dunku alanlari yazar, urun bugunku alanlari bekler. Bu test kurulumun
    GERCEKTEN urettigi dosyayi urune yukletir.

    Yeni plan alanlari betige eklenmez; PLAN_DEFAULTS ile birlestigi icin
    burada olmayan alan guvenli varsayilanini alir. Test tam da bunu olcer:
    1.10.0'da gelen include_patterns kuruluma hic yazilmiyor ve bos geliyor --
    yani taze kurulumda klasordeki HER SEY yedeklenir."""
    o = Ortam()
    try:
        G = o.modul()
        hedef = os.path.join(o.dizin, "kurulum.conf")
        sifre_d = os.path.join(o.dizin, "sifre.txt")
        ortam = dict(os.environ, PVE_GDRIVE_CONF=hedef, PGD_SIFRE_DOSYASI=sifre_d,
                     PGD_SRC_DIR=o.dump, PGD_UI_PORT="8787", PGD_ALLOW_NETWORKS="")
        r = subprocess.run([sys.executable, os.path.join(KOK, "tools", "varsayilan-conf.py")],
                           capture_output=True, text=True, env=ortam, timeout=60)
        dogru(r.returncode == 0, f"uretici hata verdi: {r.stderr[:300]}")
        dogru(os.path.exists(hedef), "config yazilmadi")
        # Sirlar: config ve sifre dosyasi baskasina okunmamali
        for yol in (hedef, sifre_d):
            mod = os.stat(yol).st_mode & 0o077
            dogru(mod == 0, f"{os.path.basename(yol)} baskasina acik: {oct(os.stat(yol).st_mode)}")

        ham = json.load(open(hedef))
        plan_ham = ham["plans"][0]
        # Betigin yazdigi her plan alani urunde TANINIYOR olmali (sema kaymasi)
        bilinmeyen = [k for k in plan_ham if k not in G.PLAN_DEFAULTS]
        dogru(not bilinmeyen, f"kurulum urunun tanimadigi plan alani yaziyor: {bilinmeyen}")
        bilinmeyen_g = [k for k in ham if k not in G.GLOBAL_DEFAULTS and k != "plans"]
        dogru(not bilinmeyen_g, f"kurulum urunun tanimadigi genel alan yaziyor: {bilinmeyen_g}")

        # Urun bu dosyayi yukleyebilmeli ve eksik alanlar varsayilana dusmeli
        # Modul yolu ice alirken bir kere okuyor; ortam degiskenini sonradan
        # degistirmek yetmez (once boyle yazildi ve plan bulunamadi).
        os.environ["PVE_GDRIVE_CONF"] = hedef
        G.CONFIG_PATH = hedef
        G.cfg(force=True)
        p = G.get_plan("gunluk")
        dogru(p, "kurulumun yazdigi plan urunde bulunamadi")
        eksik = [k for k in G.PLAN_DEFAULTS if k not in p]
        dogru(not eksik, f"plan alanlari varsayilanla tamamlanmadi: {eksik}")
        dogru(p["include_patterns"] == [],
              f"taze kurulumda filtre BOS olmali (hepsi yedeklenir): {p['include_patterns']}")
        dogru(p["enabled"] is False, "taze kurulumda plan kapali gelmeli (kullanici acsin)")

        # Ve bu planla kaynak listesi gercekten calismali
        o.dosya("vzdump-lxc-100-2026_08_09-21_00_00.tar.zst", 1024, yas_sn=7200)
        r2 = G.kaynak_dosyalar(o.dump, p)
        dogru(r2["ok"] and r2["yuklenecek"] == 1,
              f"kurulum plani ile dosya listesi calismali: {r2.get('hata') or r2}")
        dogru(len(r2["misafirler"]) == 1, "misafir ozeti kurulum planiyla da uretilmeli")
    finally:
        o.temizle()

@test("sihirbazin urettigi config da ayni semaya uyuyor", "kurulum")
def t_kurulum_sihirbaz_semasi():
    """kurulum.py ile varsayilan-conf.py iki AYRI yol; ikisi de config yaziyor.
    Biri guncellenip oteki unutulursa taze kurulum sessizce bozulur."""
    o = Ortam()
    try:
        G = o.modul()
        kay = open(os.path.join(KOK, "kurulum.py")).read()
        i = kay.find('"plans": [{')
        dogru(i > 0, "sihirbazda plan uretimi bulunamadi")
        # Yalnizca plan blogu: pencere genis tutulunca sihirbazin JSON zarfi
        # (_kip, _conf, ...) da "plan alani" sanildi -- testin kendi kusuruydu.
        blok = kay[i:kay.find("}]", i) + 2]
        alanlar = re.findall(r'"([a-z_]+)":', blok)
        bilinmeyen = [k for k in alanlar if k not in G.PLAN_DEFAULTS and k != "plans"]
        dogru(not bilinmeyen, f"sihirbaz urunun tanimadigi plan alani yaziyor: {bilinmeyen}")
        # Iki yol ayni plan alanlarini yazmali (biri gelisip oteki geride kalmasin)
        uret = open(os.path.join(KOK, "tools", "varsayilan-conf.py")).read()
        j = uret.find('"plans": [{')
        alanlar2 = set(re.findall(r'"([a-z_]+)":', uret[j:uret.find("}]", j) + 2]))
        fark = set(alanlar) ^ alanlar2
        dogru(not fark, f"sihirbaz ile etkilesimsiz kurulum ayni alanlari yazmali, fark: {fark}")
    finally: o.temizle()

@test("install.sh yapilandirma yolunu sabit yazmiyor", "kurulum")
def t_kurulum_yol_degiskeni():
    """Kurulum yolu sabitse betik yalnizca gercek bir Proxmox host'unda,
    /etc'e yazarak denenebilir -- yani pratikte hic denenmez."""
    ik = open(os.path.join(KOK, "install.sh")).read()
    dogru("PVE_GDRIVE_CONF" in ik, "install.sh PVE_GDRIVE_CONF'u tanimali")
    dogru('python3 "$here/tools/varsayilan-conf.py"' in ik,
          "config uretimi ayri dosyadan cagrilmali (gomulu python test edilemiyor)")
    # Yol yalnizca TEK yerde, varsayilan olarak gecmeli. Sihirbaz dali bu
    # denetimle yakalandi: orada yol hala sabitti ve PVE_GDRIVE_CONF yok
    # sayiliyordu (kurulum.py ise tanidigi icin ikisi ayrisiyordu).
    kalan = ik.replace('${PVE_GDRIVE_CONF:-/etc/pve-gdrive.conf}', "")
    kalan = kalan.replace('os.environ.get("PVE_GDRIVE_CONF", "/etc/pve-gdrive.conf")', "")
    dogru("/etc/pve-gdrive.conf" not in kalan,
          "config yolu birden fazla yerde sabit yazilmis: "
          + str([l.strip() for l in kalan.split("\n") if "/etc/pve-gdrive.conf" in l]))

@test("kurulum sihirbazi ekranda GORUNUR", "kurulum")
def t_sihirbaz_gorunur():
    """install.sh sihirbazi $( ) icinde calistirip son satirdaki JSON'u alir.
    $( ) stdout'u yakalar; sihirbazin sorulari da stdout'a gidince ekrana
    HICBIR SEY cikmiyordu ve kullanici goremedigi soruyu cevaplamaya
    calisiyordu. Arayuz stderr'e, yalnizca sonuc JSON'u stdout'a gitmeli."""
    o = Ortam()
    try:
        b = os.path.join(o.dizin, "bin"); os.makedirs(b, exist_ok=True)
        with open(os.path.join(b, "rclone"), "w") as f:
            f.write("#!/bin/sh\necho 'rclone v1.60.1'\n")
        os.chmod(os.path.join(b, "rclone"), 0o755)
        r = subprocess.run([sys.executable, os.path.join(KOK, "kurulum.py")],
                           input="1\n" + "\n" * 60, capture_output=True, text=True,
                           timeout=30,
                           env={**os.environ, "PVE_GDRIVE_CONF": o.cfg_yolu,
                                "PATH": b + os.pathsep + os.environ["PATH"]})
        gorunen = [x for x in r.stderr.split("\n") if x.strip()]
        dogru(len(gorunen) > 5, f"sihirbaz ekranda gorunmeli, {len(gorunen)} satir cikti")
        dogru(any("Dil" in x or "Language" in x for x in gorunen),
              "ilk soru ekranda olmali")
        # stdout YALNIZCA JSON tasimali; UI oraya sizmamali
        for satir in r.stdout.split("\n"):
            if not satir.strip(): continue
            dogru(satir.lstrip().startswith("{"),
                  f"stdout'a arayuz metni sizmis: {satir[:60]!r}")
        # Kaynakta ayrim acikca kurulu mu
        kay = open(os.path.join(KOK, "kurulum.py")).read()
        dogru("SONUC_AKISI" in kay and "sys.stdout = sys.stderr" in kay,
              "arayuz stderr'e yonlendirilmeli")
        dogru("file=SONUC_AKISI" in kay, "sonuc JSON'u gercek stdout'a gitmeli")
    finally: o.temizle()

@test("kur.sh boru + terminal ile asili kalmaz", "kurulum")
def t_kur_boru_tty():
    """GERCEK hata buydu: 'curl | bash' derken bash betigi STDIN'den okur.
    Onceki surum stdin'i /dev/tty'ye ceviriyordu; bash betigin kalanini
    klavyeden beklemeye basliyor, ekrana HICBIR SEY yazmadan asili kaliyordu.
    Proxmox web konsolunda tam olarak bu yasandi.

    Test gercek kur.sh'in stdin isleyen onsozunu calistirir."""
    ham = open(os.path.join(KOK, "kur.sh")).read()
    kesme = ham.find('bilgi "pve-gdrive-backup kurulumu basliyor"')
    dogru(kesme > 0, "kur.sh ilk bilgi satirini icermeli")
    onsoz = ham[:kesme] + '\necho ONSOZ-GECILDI\necho SONA-KADAR-OKUNDU\n'
    # root kontrolu testi durdurmasin
    onsoz = onsoz.replace('[ "$(id -u)" = "0" ] || hata "root olarak calistir (sudo -i)"', "")

    cikti, durum = _boru_ve_tty_ile_kos(onsoz)
    dogru(durum == "bitti", f"betik asili kaldi ({durum}); cikti: {cikti.strip()[:80]!r}")
    dogru("SONA-KADAR-OKUNDU" in cikti,
          f"bash betigin sonuna ulasamadi - stdin calinmis olabilir: {cikti.strip()[:120]!r}")

    # Kirik desen geri gelmesin: kendi stdin'imizi terminale cevirmek yasak
    dogru("exec 0<&3" not in ham,
          "bash'in kendi stdin'i terminale cevrilmemeli (betigin kalani oradan okunuyor)")
    # Terminal yine de sihirbaza ulasabilmeli
    dogru("</dev/tty" in ham, "sihirbaza terminal ayrica verilmeli")

@test("tek satirlik kurulum sessizce asilmaz", "kurulum")
def t_kur_zaman_asimi():
    """Kurulum ilk denemede curl'de takilip ekrana HICBIR SEY yazmadan asili
    kalmisti. Ag komutlarinin hepsinde zaman asimi olmali ve ilk satir hemen
    basilmali ki nerede takildigi anlasilsin."""
    k = open(os.path.join(KOK, "kur.sh")).read()
    # Her GERCEK curl/wget cagrisinda zaman asimi olmali.
    # \s satir sonunu da yutuyor; [ \t]* kullan ve echo icindeki ornekleri atla.
    for satir in k.split("\n"):
        ilk = satir.strip()
        if not ilk.startswith(("curl ", "wget ")): continue
        dogru("timeout" in ilk or " -m " in ilk,
              f"zaman asimi yok: {ilk[:70]}")
    dogru("connect-timeout" in k, "baglanti zaman asimi olmali")
    # Erisim kontrolu ve yol gosteren hata mesaji
    dogru("internet erisimi kontrol ediliyor" in k, "erisim onceden kontrol edilmeli")
    for ipucu in ("resolv.conf", "https_proxy", "ping"):
        dogru(ipucu in k, f"hata mesaji '{ipucu}' ipucunu vermeli")
    # Ilk bilgi satiri ag islerinden ONCE gelmeli
    dogru(k.index("kurulumu basliyor") < k.index("curl -fsS --connect-timeout"),
          "ilk satir ag isinden once basilmali")
    # apt de sonsuza kadar beklememeli
    dogru("Acquire::http::Timeout" in k, "apt zaman asimi olmali")

@test("kurulum ciktisindaki komutlar gercekten var", "kurulum")
def t_kurulum_komutlari():
    """Kurulum sonunda tavsiye edilen komut yoksa kullanici ilk denemede
    duvara toslar."""
    ik = open(os.path.join(KOK, "install.sh")).read()
    o = Ortam()
    try:
        G = o.modul()
        kaynak = open(BETIK).read()
        for komut in re.findall(r"pve-gdrive (\w[\w-]*)", ik):
            if komut in ("saglik", "plans", "oturumlar", "disa-aktar", "ice-aktar",
                         "version", "status", "tick", "run", "serve", "init", "snapshot"):
                dogru(f'"{komut}"' in kaynak, f"'{komut}' komutu programda tanimli olmali")
        # version komutu sadece surumu basmali (kurulum ciktisinda kullaniliyor)
        r = subprocess.run([sys.executable, BETIK, "version"], capture_output=True, text=True,
                           env={**os.environ, "PVE_GDRIVE_CONF": o.cfg_yolu, "PVE_GDRIVE_QUIET": "1"})
        cikti = r.stdout.strip()
        dogru(re.match(r"^\d+\.\d+\.\d+$", cikti), f"'version' sade surum basmali: {cikti!r}")
        esit(cikti, G.SURUM, "surum kaynakla ayni olmali")
        # Betikte adi gecen yardimci dosyalar gercekten var mi
        for dosya in ("proxmox-link.sh", "kurulum.py"):
            dogru(os.path.exists(os.path.join(KOK, dosya)), f"{dosya} depoda olmali")
    finally: o.temizle()

@test("systemd birimleri hata bildirimi tanimlar", "izleme")
def t_systemd_onfailure():
    kok = os.path.join(KOK, "systemd")
    sablon = os.path.join(kok, "pve-gdrive-bildir@.service")
    dogru(os.path.exists(sablon), "bildirim sablon birimi olmali")
    ic = open(sablon).read()
    dogru("pve_gdrive.py bildir %i" in ic, "sablon coken birimin adini gecmeli")
    for birim in ("pve-gdrive-ui.service", "pve-gdrive-tick.service"):
        s2 = open(os.path.join(kok, birim)).read()
        dogru("OnFailure=pve-gdrive-bildir@%n.service" in s2, f"{birim} OnFailure tanimlamali")
    tick = open(os.path.join(kok, "pve-gdrive-tick.service")).read()
    dogru("TimeoutStartSec=14h" in tick.splitlines(),
          "tick sonsuza kadar surmemeli, ama yavas gunde de kesilmemeli (14 saat)")

@test("rclone hata satirlari aninda loga yazilir", "izleme")
def t_rclone_hata_logu():
    """do_copy uzerinden, gercek bir alt surecle: hata ciktinin ortasinda kalsa da
    (son 4 satirda degilse de) loga dusmeli; satir sayisi sinirli olmali."""
    o = Ortam()
    try:
        o.plan()
        c = o.oku_cfg(); c["rclone_tail_lines"] = 5; o.yaz_cfg(c)
        G = o.modul(); G.load_cfg(); G.cfg(force=True)
        sahte = os.path.join(o.dizin, "rclone-hatali")
        with open(sahte, "w") as f:
            f.write("#!" + sys.executable + "\n"
                    "print('<3>ERROR : a.zst: Failed to copy: reset https://x/?upload_id=GIZLI&b=1')\n"
                    "print('2026/12/18 05:00:00 ERROR : b.zst: ikinci bicim')\n"
                    "print('<6>INFO  : ERROR : adli-dosya: Copied (new)')\n"
                    "for i in range(20): print('<3>ERROR : dolgu', i)\n"
                    "for i in range(20): print('<6>INFO  : sonraki', i)\n")
        os.chmod(sahte, 0o755)
        gercek = G.subprocess.Popen
        o.yamala(G.subprocess, "Popen", lambda a, **k: gercek([sahte], **k))
        G.do_copy(next(x for x in G.load_cfg()["plans"] if x["id"] == "p1"))
        ic = open(c["log_file"]).read()
        dogru("a.zst: Failed to copy" in ic, "ortadaki hata loga dusmeli")
        dogru("b.zst: ikinci bicim" in ic, "tarihli bicim de taninmali")
        dogru("GIZLI" not in ic, "yukleme oturum kimligi loga yazilmamali")
        dogru("adli-dosya" not in ic, "INFO satiri hata sayilmamali")
        esit(ic.count("rclone: <3>ERROR") + ic.count("rclone: 2026/"), 5, "satir siniri")
        dogru("gerisi yazilmayacak" in ic, "sinir asildigi soylenmeli")
    finally: o.temizle()

@test("koprunun altindaki uplink secilir", "bantgenisligi")
def t_wan_iface():
    """Proxmox'ta varsayilan rota vmbr0 gibi bir kopruden gecer. Koprunun
    sayaclari VM<->VM yerel trafigi de sayar; o trafik internete cikmaz ve
    yukleme hizimizla yarismaz. Olcum koprunun uplink uyesinden yapilmali."""
    o = Ortam()
    try:
        G = o.modul()
        sahte = os.path.join(o.dizin, "sys")
        def ag(ad, kopru=False, uyeler=(), bond=False, fiziksel=False):
            d = os.path.join(sahte, ad); os.makedirs(d, exist_ok=True)
            if kopru:
                os.makedirs(os.path.join(d, "bridge"), exist_ok=True)
                for u in uyeler: os.makedirs(os.path.join(d, "brif", u), exist_ok=True)
            if bond: os.makedirs(os.path.join(d, "bonding"), exist_ok=True)
            if fiziksel: os.makedirs(os.path.join(d, "device"), exist_ok=True)
        ag("vmbr0", kopru=True, uyeler=["bond0", "tap105i0", "veth100i0", "fwpr102p0"])
        ag("bond0", bond=True); ag("eno1", fiziksel=True)
        G.kopru_mu = lambda i: os.path.isdir(os.path.join(sahte, i, "bridge"))
        gercek_kopru_uplink = G.kopru_uplink
        def sahte_uplink(i):
            try: uyeler = sorted(os.listdir(os.path.join(sahte, i, "brif")))
            except Exception: return ""
            aday = [u for u in uyeler if not u.startswith(G.SANAL_ONEK)]
            for u in aday:
                if os.path.isdir(os.path.join(sahte, u, "bonding")): return u
            for u in aday:
                if os.path.exists(os.path.join(sahte, u, "device")): return u
            return aday[0] if aday else ""
        G.kopru_uplink = sahte_uplink
        G.default_iface = lambda: "vmbr0"
        i, neden = G.wan_iface()
        esit(i, "bond0", "bond uplink secilmeliydi")
        dogru("uplink" in neden, f"sebep aciklanmali: {neden}")
        esit(G.wan_iface("eno3")[0], "eno3", "elle secim her zaman kazanir")
        # Kopru degilse dokunulmaz
        G.default_iface = lambda: "eno1"
        esit(G.wan_iface()[0], "eno1", "kopru olmayan arayuz oldugu gibi kalir")
        # Sanal uyeler asla secilmez
        G.kopru_uplink = gercek_kopru_uplink
        for sanal in ("tap105i0", "veth100i0", "fwpr102p0", "fwbr1i0", "docker0"):
            dogru(sanal.startswith(G.SANAL_ONEK), f"{sanal} sanal sayilmali")
        dogru(not "bond0".startswith(G.SANAL_ONEK), "bond0 sanal sayilmamali")
    finally: o.temizle()

@test("hat kapasitesi olculerek ogrenilir ve kalici yazilir", "bantgenisligi")
def t_bw_ogrenme():
    """Arayuzun bag hizi internet yukleme hizini gostermez. Olculen deger
    saklanir; gerileme icin kolayca dusmemeli."""
    o = Ortam()
    try:
        o.plan()
        G = o.modul()
        esit(G.bw_ogrenilen_oku("p1"), 0.0, "baslangicta olcum yok")
        G.bw_ogrenilen_yaz("p1", 8_086_657)              # 7.7 MB/sn
        esit(int(G.bw_ogrenilen_oku("p1")), 8_086_657, "olcum kalici olmali")
        s = G.pstate(G.read_state(), "p1")
        dogru(s.get("bw_olculen_zaman"), "olcum zamani da yazilmali")
        # varsayilan kip ogrenme
        esit(G.get_plan("p1")["bw_auto_link_mode"], "ogren", "varsayilan kip ogrenme")
        o.plan(bw_auto_link_mode="sacma")
        esit(G.get_plan("p1")["bw_auto_link_mode"], "ogren", "gecersiz kip varsayilana doner")
        o.plan(bw_auto_link_mode="manuel")
        esit(G.get_plan("p1")["bw_auto_link_mode"], "manuel", "manuel kip korunur")
    finally: o.temizle()

@test("host yapilandirma arsivi ozel anahtarlari almaz", "yapilandirma")
def t_hostconf_gizli():
    """Kume CA anahtari ve authkey.key sifresiz Drive'a cikmamali.
    authorized_keys ise ACIK anahtar dosyasi: dahil olmali, yoksa geri
    yuklemede SSH erisimi kaybolur."""
    o = Ortam()
    try:
        import tarfile
        sahte = os.path.join(o.dizin, "etc", "pve")
        os.makedirs(os.path.join(sahte, "priv", "acme"))
        os.makedirs(os.path.join(sahte, "lxc"))
        yaz = lambda yol, ic: open(yol, "w").write(ic)
        yaz(os.path.join(sahte, "storage.cfg"), "dir: local\n")
        yaz(os.path.join(sahte, "lxc", "100.conf"), "arch: amd64\n")
        yaz(os.path.join(sahte, "priv", "pve-root-ca.key"), "GIZLI-CA-ANAHTARI")
        yaz(os.path.join(sahte, "priv", "authkey.key"), "GIZLI-TICKET-ANAHTARI")
        yaz(os.path.join(sahte, "priv", "authorized_keys"), "ssh-ed25519 AAAA acik")
        yaz(os.path.join(sahte, "priv", "shadow.cfg"), "kullanici:$5$hash")
        yaz(os.path.join(sahte, "priv", "acme", "account.json"), "{}")
        p = o.plan(host_config_paths=[sahte], host_config_json=False)
        G = o.modul()
        hedef = os.path.join(o.dizin, "cikti"); os.makedirs(hedef)
        uretilen, n, atlanan = G.hostconf_uret(G.get_plan("p1"), hedef)
        dogru(len(uretilen) == 1 and uretilen[0].endswith(".tar.gz"), f"arsiv: {uretilen}")
        with tarfile.open(uretilen[0]) as t:
            adlar = t.getnames()
            govde = t.extractfile("OKUBENI.txt").read().decode()
        var = lambda parca: any(parca in a for a in adlar)
        dogru(var("storage.cfg"), "storage.cfg alinmali")
        dogru(var("lxc/100.conf"), "CT tanimi alinmali")
        dogru(var("authorized_keys"), "acik anahtar listesi alinmali")
        for gizli in ("pve-root-ca.key", "authkey.key", "shadow.cfg", "account.json"):
            dogru(not var(gizli), f"{gizli} arsive GIRMEMELI")
        # Icerik duzeyinde de dogrula: ad eslesmesi yetmez
        with tarfile.open(uretilen[0]) as t:
            hepsi = b"".join(t.extractfile(a).read() for a in adlar
                             if t.getmember(a).isfile())
        dogru(b"GIZLI-CA-ANAHTARI" not in hepsi, "CA anahtarinin icerigi sizmamali")
        dogru(b"GIZLI-TICKET-ANAHTARI" not in hepsi, "ticket anahtari sizmamali")
        dogru("pve-root-ca.key" in govde, "atlananlar OKUBENI'de listelenmeli")
        dogru(oct(os.stat(uretilen[0]).st_mode)[-3:] == "600", "arsiv 600 olmali")
        dogru(len(atlanan) >= 4, f"atlanan sayisi: {atlanan}")
    finally: o.temizle()

@test("yapilandirma arsivleri kendi saklama kuralina uyar", "yapilandirma")
def t_hostconf_saklama():
    o = Ortam()
    try:
        o.plan(keep_days=3, host_config_keep_count=2)
        G = o.modul()
        from datetime import datetime, timedelta
        adlar = []
        for gun in (0, 1, 2, 5, 9, 20):        # 5,9,20 gun onceki uc dosya eski
            t = datetime.now() - timedelta(days=gun, hours=1)
            adlar.append(f"pve-config-pve-{t:%Y_%m_%d-%H_%M_%S}.tar.gz")
        for a in adlar: o.drive_ekle(a)
        files = [{"Name": a, "Size": 1000, "IsDir": False} for a in adlar]
        files.append({"Name": "vzdump-qemu-100-2020_01_01-00_00_00.vma.zst",
                      "Size": 5, "IsDir": False})
        o.drive_ekle("vzdump-qemu-100-2020_01_01-00_00_00.vma.zst", 5)
        n = G.hostconf_prune(G.get_plan("p1"), files)
        dogru(n == 3, f"3 eski arsiv silinmeliydi, {n} silindi")
        kalan = [x for x in o.drive() if x.startswith("pve-config-")]
        dogru(len(kalan) == 3, f"3 arsiv kalmaliydi, kalan: {kalan}")
        dogru("vzdump-qemu-100-2020_01_01-00_00_00.vma.zst" in o.drive(),
              "vzdump dosyasina dokunulmamali")
        dogru(G.RE_HOSTCONF.match(adlar[0]), "kalip kendi adiyla eslesmeli")
        dogru(not G.RE_HOSTCONF.match("vzdump-qemu-100-2020_01_01-00_00_00.vma.zst"),
              "vzdump dosyasi yapilandirma sanilmamali")
    finally: o.temizle()

@test("yapilandirma secenekleri plana kaydedilip geri okunur", "yapilandirma")
def t_hostconf_form():
    """Arayuzdeki uc alan (e-hc / e-hcj / e-hck) plana yaziliyor mu?
    Alan tabloya eklenip sunucuda normalize edilmezse kutu isaretlenir ama
    kaydedilmez - sessizce calismayan bir ayar en kotusu."""
    o = Ortam()
    try:
        G = o.modul()
        r = G.save_plan({"name": "Deneme", "remote": "gdrive:x",
                         "host_config_enabled": False, "host_config_json": False,
                         "host_config_keep_count": 7})
        dogru(r["ok"], r.get("msg"))
        p = G.get_plan(r["id"])
        esit(p["host_config_enabled"], False, "kapali secim korunmali")
        esit(p["host_config_json"], False, "json secimi korunmali")
        esit(p["host_config_keep_count"], 7, "adet korunmali")
        G.save_plan({"id": r["id"], "name": "Deneme", "remote": "gdrive:x",
                     "host_config_enabled": True, "host_config_keep_count": 45})
        p = G.get_plan(r["id"])
        esit(p["host_config_enabled"], True, "acik secim korunmali")
        esit(p["host_config_keep_count"], 45, "yeni adet korunmali")
        # sacma deger varsayilana donsun, plan bozulmasin
        G.save_plan({"id": r["id"], "name": "Deneme", "remote": "gdrive:x",
                     "host_config_keep_count": "abc"})
        esit(G.get_plan(r["id"])["host_config_keep_count"],
             G.GLOBAL_DEFAULTS["host_config_keep_count"], "gecersiz deger varsayilana doner")
        # Arayuz alanlari gomulu pakette gercekten var mi
        for parca in ('id="e-hc"', 'id="e-hcj"', 'id="e-hck"', "host_config_enabled"):
            dogru(parca in G.HTML, f"'{parca}' arayuzde bulunmali")
    finally: o.temizle()

@test("yapilandirma yedegi kapaliyken hicbir sey uretmez", "yapilandirma")
def t_hostconf_kapali():
    o = Ortam()
    try:
        o.plan(host_config_enabled=False)
        G = o.modul()
        y, n, hata = G.hostconf_yukle(G.get_plan("p1"))
        dogru((y, n, hata) == (0, 0, ""), f"kapaliyken sessiz kalmali: {(y, n, hata)}")
    finally: o.temizle()

@test("birincil hedef coktugunde yedege gecilir", "hedefler")
def t_yedek_hedef():
    o = Ortam()
    try:
        for g in range(3): o.vzdump_seti("qemu-100", g)
        o.plan(remote="gdrive:birincil", yedek_hedefler=["gdrive:yedek1", "gdrive:yedek2"])
        G = o.modul()
        gercek = G.do_copy
        cagrilar = []
        def sahte_copy(pl):
            cagrilar.append(pl["remote"])
            if pl["remote"] == "gdrive:birincil": return False, 0     # birincil coktu
            return gercek(pl)
        G.do_copy = sahte_copy
        ok, yuklenen, yarim, aktif, denemeler = G._asama_kopyala(G.get_plan("p1"), "p1")
        dogru(ok, "yedek hedef basarili olmaliydi")
        esit(aktif, "gdrive:yedek1", "ilk calisan yedek secilmeli")
        esit(cagrilar, ["gdrive:birincil", "gdrive:yedek1"],
             f"sirayla denenmeli ve ilk basarida durmali: {cagrilar}")
        esit([d["ok"] for d in denemeler], [False, True], "denemeler kaydedilmeli")
    finally: o.temizle()

@test("YEDEGE DUSUNCE BIRINCIDEKI YEDEKLER SILINMEZ", "hedefler")
def t_yedek_hedef_silme_guvenligi():
    """Projenin en onemli guvenlik kuralinin coklu hedef uzantisi.
    Yedek hesaba dustugumuz gun birincideki eski yedekler silinirse,
    birincil hesap duzeldiginde orada hicbir sey kalmamis olur."""
    o = Ortam()
    try:
        for g in range(0, 6): o.vzdump_seti("qemu-100", g)
        o.plan(remote="gdrive:birincil", yedek_hedefler=["gdrive:yedek1"],
               keep_days=1, keep_count=1)
        G = o.modul()
        # Once birincile gercek yedekler koy (saglikli gun)
        G.do_copy(G.plan_hedefle(G.get_plan("p1"), "gdrive:birincil"))
        birincil_once = o.drive_hedef("gdrive:birincil")
        dogru(len(birincil_once) >= 6, f"birincile yazilmali: {len(birincil_once)}")

        # Simdi birincil coksun, yedege dusulsun
        gercek = G.do_copy
        G.do_copy = lambda pl: (False, 0) if pl["remote"] == "gdrive:birincil" else gercek(pl)
        G.do_run("p1", "test")

        st = G.pstate(G.read_state(), "p1")
        esit(st["aktif_hedef"], "gdrive:yedek1", "yedege dusmeli")
        esit(st["status"], "basarili", "calisma basarili sayilmali")

        # ASIL KONTROL: birincile hic dokunulmamis olmali
        esit(o.drive_hedef("gdrive:birincil"), birincil_once,
             "birincildeki dosyalar AYNEN durmali - veri kaybi olmamali")
        esit(o.drive_hedef("gdrive:birincil", copte=True), [],
             "birincilden hicbir sey cope gitmemeli")

        # Buna karsilik yazilan hedefte retention CALISMIS olmali (is yapiliyor)
        dogru(o.drive_hedef("gdrive:yedek1"), "yedege yazilmis olmali")
        dogru(o.drive_hedef("gdrive:yedek1", copte=True),
              "yazilan hedefte saklama kurali uygulanmis olmali")
    finally: o.temizle()

@test("tum hedefler coktugunde hicbir silme yapilmaz", "hedefler")
def t_tum_hedefler_cokerse():
    o = Ortam()
    try:
        for g in range(0, 6): o.vzdump_seti("qemu-100", g)
        o.plan(remote="gdrive:birincil", yedek_hedefler=["gdrive:yedek1"],
               keep_days=1, keep_count=1)
        G = o.modul()
        G.do_copy(G.plan_hedefle(G.get_plan("p1"), "gdrive:birincil"))
        once = o.drive_hedef("gdrive:birincil")
        G.do_copy = lambda pl: (False, 0)          # hepsi coktu
        G.do_run("p1", "test")
        st = G.pstate(G.read_state(), "p1")
        esit(st["status"], "HATA", "hepsi cokunce HATA olmali")
        dogru(st["aktif_hedef"] is None, "aktif hedef olmamali")
        dogru("RETENTION ATLANDI" in st["summary"], f"retention atlanmali: {st['summary']}")
        esit(o.drive_hedef("gdrive:birincil"), once, "hicbir dosya silinmemeli")
        esit(o.drive_hedef("gdrive:birincil", copte=True), [], "hicbir sey cope gitmemeli")
    finally: o.temizle()

@test("hedef listesi normalize edilir", "hedefler")
def t_hedef_normalize():
    o = Ortam()
    try:
        # Birincilin tekrari tehlikeli (ayni yere iki kez denenir), tekrarlar anlamsiz
        o.plan(remote="gdrive:ana", yedek_hedefler=["gdrive:ana", "gdrive:b",
                                                    "gdrive:b", "", "bozuk-iki-nokta-yok"])
        G = o.modul()
        p = G.get_plan("p1")
        esit(p["yedek_hedefler"], ["gdrive:b"], f"temizlenmeli: {p['yedek_hedefler']}")
        esit(G.plan_hedefleri(p), ["gdrive:ana", "gdrive:b"], "sira korunmali")
        # Hedefe gore plan kopyasi asil plani bozmamali
        q = G.plan_hedefle(p, "gdrive:b")
        esit(q["remote"], "gdrive:b", "kopyada hedef degismeli")
        esit(p["remote"], "gdrive:ana", "asil plan degismemeli")
    finally: o.temizle()

@test("saglayici kaydi tutarli ve arayuze aktariliyor", "hedefler")
def t_saglayicilar():
    o = Ortam()
    try:
        G = o.modul()
        dogru("drive" in G.SAGLAYICILAR, "Google Drive olmali")
        # Yalnizca Drive gercek hesapla dogrulandi; digerleri boyle isaretlenmeli
        esit([t for t, v in G.SAGLAYICILAR.items() if v["dogrulandi"]], ["drive"],
             "yalnizca gercekten denenen 'dogrulandi' olmali")
        for tur, v in G.SAGLAYICILAR.items():
            for alan in ("ad", "simge", "auth", "olustur", "dogrulandi", "not"):
                dogru(alan in v, f"{tur} icin '{alan}' tanimli olmali")
        esit(G.saglayici("drive")["olustur"], ["scope=drive.file"],
             "drive kisitli kapsamla olusturulmali")
        esit(G.saglayici("boyle-bir-sey-yok")["ad"], "Google Drive", "bilinmeyen tur varsayilana duser")
        # Desteklenmeyen tur reddedilmeli, sessizce drive'a dusmemeli
        dogru(not G.auth_start("uydurma")["ok"], "bilinmeyen saglayici reddedilmeli")
        dogru(not G.remote_create("x", "{}", "uydurma")["ok"], "bilinmeyen turde hesap acilmamali")
        liste = G.saglayici_listesi()
        dogru(len(liste) == len(G.SAGLAYICILAR), "hepsi listelenmeli")
        dogru(all("kurulu" in x for x in liste), "kurulu bilgisi olmali")

        # Tespit hatasi CALISAN bir saglayiciyi gizlememeli. Ilk yazimda
        # kural tersti ve Drive dahil hepsi "rclone tanimiyor" gorunuyordu;
        # arayuzdeki hesap ekleme listesi tamamen bosalirdi.
        for bozuk in ((1, "bu json degil", ""), (0, "", ""), (0, "{}", ""), (1, "", "hata")):
            G._SAGLAYICI_ONBELLEK.update(zaman=0, adlar=None)
            G.rclone = lambda a, timeout=None, _c=bozuk: _c
            dogru(G.rclone_saglayici_adlari() is None, f"cozulemeyen cikti None olmali: {bozuk}")
            dogru(all(x["kurulu"] for x in G.saglayici_listesi()),
                  f"tespit basarisizken hicbiri gizlenmemeli: {bozuk}")
        # Gecerli JSON gelince gercekten suzmeli
        G._SAGLAYICI_ONBELLEK.update(zaman=0, adlar=None)
        G.rclone = lambda a, timeout=None: (
            0, '[{"Name":"drive"},{"Name":"dropbox"}]', "")
        d = {x["tur"]: x["kurulu"] for x in G.saglayici_listesi()}
        dogru(d["drive"] and d["dropbox"], "tanidiklar kurulu olmali")
        dogru(not d["box"], "tanimadigi kurulu sayilmamali")
    finally: o.temizle()

@test("yedek hedef arayuzu gomulu", "arayuz")
def t_yedek_hedef_arayuz():
    o = Ortam()
    try:
        G = o.modul()
        h = G.HTML
        for parca in ("e-yh-liste", "yhEkle", "yhTopla", "yhDoldur", "yhOzet",
                      "yedek_hedefler", "a-tur", "saglayiciDegisti"):
            dogru(parca in h, f"'{parca}' arayuzde bulunmali")
        dogru("yedek_hedefler: yhTopla()" in h, "kaydederken gonderilmeli")
    finally: o.temizle()

@test("olay yayini yavas istemciden etkilenmez", "canli")
def t_olay_yayini():
    o = Ortam()
    try:
        G = o.modul()
        y = G.OlayYayini(kuyruk_max=3, abone_max=2)
        a = y.abone_ol(); b = y.abone_ol()
        dogru(a is not None and b is not None, "iki abone kabul edilmeli")
        dogru(y.abone_ol() is None, "sinir asilinca yeni abone reddedilmeli")
        for i in range(10): y.yayinla("t", {"i": i})
        alinan = []
        while True:
            pk = y.bekle(a, 0.01)
            if not pk: break
            alinan.append(pk[1]["i"])
        dogru(len(alinan) == 3, f"kuyruk sinirli olmali, {len(alinan)} geldi")
        dogru(alinan == [7, 8, 9], f"en yeni olaylar kalmali, {alinan}")
        dogru(y.bekle(b, 0.01) is not None, "diger abone etkilenmemeli")
        y.ayril(a); y.ayril(b)
        dogru(y.abone_sayisi() == 0, "ayrilan abone temizlenmeli")
        dogru(y.bekle(a, 0.01) is None, "ayrilan abone icin bekle None donmeli")
    finally: o.temizle()

@test("izleyici degisikligi olaya cevirir, degismeyeni yollamaz", "canli")
def t_izleyici():
    o = Ortam()
    try:
        o.plan()
        G = o.modul()
        no = G.OLAY.abone_ol()
        try:
            durum = G._izleyici_turu({})          # ilk tur: yalnizca taban alinir
            dogru(G.OLAY.bekle(no, 0.01) is None, "ilk turda olay yollanmamali")
            durum2 = G._izleyici_turu(durum)
            dogru(G.OLAY.bekle(no, 0.01) is None, "degisiklik yokken olay olmamali")
            G.log("izleyici testi satiri")        # log dosyasi buyudu
            G._izleyici_turu(durum2)
            pk = G.OLAY.bekle(no, 0.01)
            dogru(pk is not None and pk[0] == "log", f"log olayi beklenirdi: {pk}")
            dogru(any("izleyici testi" in x for x in pk[1]["satirlar"]),
                  "yeni satir olayda olmali")
            durum3 = G._izleyici_turu(G._izleyici_turu({}))
            G.put_pstate("p1", {"status": "basarili"})   # state.json degisti
            G._izleyici_turu(durum3)
            turler = []
            while True:
                pk = G.OLAY.bekle(no, 0.01)
                if not pk: break
                turler.append(pk[0])
            dogru("durum" in turler, f"durum olayi beklenirdi: {turler}")
        finally: G.OLAY.ayril(no)
    finally: o.temizle()

@test("canli akis ucu SSE bicimi dondurur", "canli")
def t_sse_ucu():
    o = Ortam()
    try:
        o.plan()
        s = o.sunucu()
        r = s.istek("/api/events", akis=True)
        dogru(r.getheader("Content-Type", "").startswith("text/event-stream"),
              f"content-type yanlis: {r.getheader('Content-Type')}")
        dogru(r.getheader("X-Accel-Buffering") == "no", "vekil arabellegi kapatilmali")
        ham = r.read(400).decode("utf-8", "replace")
        dogru("retry:" in ham, "yeniden baglanma araligi bildirilmeli")
        dogru("event: durum" in ham, "acilista tam durum yollanmali")
        dogru('"plans"' in ham, "durum paketi planlari icermeli")
        r.close()
    finally: o.temizle()

@test("degisiklik uctan uca akisa dusuyor", "canli")
def t_sse_uctan_uca():
    """Zincirin tamami: diskteki degisiklik -> izleyici -> yayin -> HTTP akisi."""
    import threading as _t
    o = Ortam()
    try:
        o.plan()
        c = o.oku_cfg(); c["sse_watch_ms"] = 100; c["sse_ping_sec"] = 1; o.yaz_cfg(c)
        s = o.sunucu()
        G = s.G                       # sunucu ile ayni modul ornegi
        G.cfg(force=True)
        dur = _t.Event()
        _t.Thread(target=G.izleyici_dongusu, args=(dur,), daemon=True).start()
        r = s.istek("/api/events", akis=True, zaman=10)
        try:
            r.readline()                                  # retry satiri
            basla = time.time()
            while "event: durum" not in r.readline().decode("utf-8", "replace"):
                dogru(time.time() - basla < 5, "acilis durumu gelmedi")
            G.log("uctan uca test satiri")                # log dosyasi degisti
            G.put_pstate("p1", {"status": "basarili", "summary": "uctan uca"})
            gorulen, basla = set(), time.time()
            while time.time() - basla < 6 and not {"log", "durum"} <= gorulen:
                ln = r.readline().decode("utf-8", "replace")
                if ln.startswith("event: "): gorulen.add(ln[7:].strip())
            dogru("log" in gorulen, f"log olayi akisa dusmeliydi: {gorulen}")
            dogru("durum" in gorulen, f"durum olayi akisa dusmeliydi: {gorulen}")
        finally:
            r.close(); dur.set()
        # Abone kopunca kayit temizlenmeli, is parcacigi sizmasin
        basla = time.time()
        while G.OLAY.abone_sayisi() and time.time() - basla < 6: time.sleep(0.05)
        dogru(G.OLAY.abone_sayisi() == 0,
              "kopan abone temizlenmeli (ping kopmayi fark etmeli)")
    finally: o.temizle()

@test("beni hatirla servis yeniden baslayinca yasar", "guvenlik")
def t_hatirla_kalici():
    o = Ortam()
    try:
        G = o.modul()
        gecici = G.new_session("root", "10.0.0.5", kalici=False)
        kalici = G.new_session("root", "10.0.0.5", kalici=True)
        dogru(G.get_session(kalici, "10.0.0.5") is not None, "oturum acilmali")
        G.DEPO.sifirla()                       # servis yeniden basladi
        esit(len(G.SESSIONS), 0, "bellek gercekten bosalmali")
        dogru(G.DEPO.kalicilari_yukle() == 1, "yalnizca kalici oturum geri gelmeli")
        dogru(G.get_session(kalici, "10.0.0.5") is not None, "hatirlanan oturum yasamali")
        dogru(G.get_session(gecici, "10.0.0.5") is None, "gecici oturum yasamamali")
        import os
        dogru(oct(os.stat(G.oturum_dosyasi()).st_mode)[-3:] == "600", "token dosyasi 600 olmali")
    finally: o.temizle()

@test("ikinci surec oturum dosyasini ezmez", "guvenlik")
def t_oturum_cok_surec():
    """kalicilari_yaz() yalnizca kendi belleginikini yaziyordu: dosyayi
    yuklememis ikinci bir surec (tick, CLI, yeni servis) yazdiginda oteki
    oturumlari siliyordu. Olculdu: dosya 250 -> 243 bayt, oncekinin yerine gecti."""
    o = Ortam()
    try:
        G1 = o.modul()
        t1 = G1.new_session("admin", "10.0.0.1", kalici=True)
        dogru(len(json.load(open(G1.oturum_dosyasi()))["oturumlar"]) == 1, "ilk oturum yazilmali")

        G2 = o.modul()                      # dosyayi hic yuklememis ikinci surec
        esit(len(G2.SESSIONS), 0, "ikinci surecin bellegi bos olmali")
        t2 = G2.new_session("admin", "10.0.0.2", kalici=True)

        diskte = json.load(open(G1.oturum_dosyasi()))["oturumlar"]
        dogru(t1 in diskte, "BIRINCI surecin oturumu SILINMEMELI")
        dogru(t2 in diskte, "ikinci surecin oturumu da yazilmali")
        esit(len(diskte), 2, f"ikisi de durmali: {len(diskte)}")

        # Cikis yapilan oturum birlestirme sirasinda GERI GELMEMELI
        with G1._SEC_LOCK:
            G1.SESSIONS.pop(t1, None); G1.DEPO._dusen.add(t1)
        G1.DEPO.kalicilari_yaz("cikis")
        diskte = json.load(open(G1.oturum_dosyasi()))["oturumlar"]
        dogru(t1 not in diskte, "cikis yapilan oturum diriltilmemeli")
        dogru(t2 in diskte, "digeri korunmali")
    finally: o.temizle()

@test("beni hatirla gercek HTTP akisinda yasiyor", "guvenlik")
def t_hatirla_uctan_uca():
    """1.3.1'de yalnizca depo test edilmisti, giris akisi degil.
    Burada gercek sunucuya giris yapilir, servis yeniden baslatilir ve
    AYNI CEREZ hala gecerli mi diye bakilir."""
    import threading as _t, urllib.parse
    o = Ortam()
    try:
        c = o.oku_cfg(); c["captcha_enabled"] = False; c["allow_networks"] = []
        c["ui_user"] = "admin"; c["ui_pass"] = "sifre123"; o.yaz_cfg(c)
        G = o.modul(); G.ensure_hashed_pw()
        srv = G.ThreadingHTTPServer(("127.0.0.1", 0), G.H); srv.daemon_threads = True
        _t.Thread(target=srv.serve_forever, daemon=True).start()
        o._srv = srv
        taban = f"http://127.0.0.1:{srv.server_address[1]}"

        class Yonlendirme(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a): return None
        op = urllib.request.build_opener(Yonlendirme)
        gov = urllib.parse.urlencode({"user": "admin", "pass": "sifre123",
                                      "remember": "1"}).encode()
        try:
            op.open(urllib.request.Request(taban + "/login", data=gov,
                    headers={"Content-Type": "application/x-www-form-urlencoded"}))
            cerez = ""
        except urllib.error.HTTPError as e:
            cerez = e.headers.get("Set-Cookie", "")
        dogru("pgs=" in cerez, f"oturum cerezi verilmeli: {cerez}")
        dogru("Max-Age=" in cerez, "hatirlanan oturumda Max-Age olmali (tarayici kapaninca silinmesin)")
        dogru("HttpOnly" in cerez, "cerez HttpOnly olmali")
        # Strict, disaridan gelen gezinmede cerezi gondermez -> oturum yokmus gibi gorunur
        dogru("SameSite=Lax" in cerez, f"SameSite Lax olmali: {cerez}")
        tok = cerez.split("pgs=")[1].split(";")[0]

        def kimim():
            rq = urllib.request.Request(taban + "/api/status",
                                        headers={"Cookie": "pgs=" + tok})
            try:
                with urllib.request.urlopen(rq, timeout=5) as x:
                    return json.loads(x.read()).get("user")
            except urllib.error.HTTPError as e:
                return f"HTTP {e.code}"
        esit(kimim(), "admin", "giristen hemen sonra oturum gecerli olmali")

        G.DEPO.sifirla()                      # servis yeniden basladi
        esit(len(G.SESSIONS), 0, "bellek gercekten bosalmali")
        G._KALICI_DAMGA["mtime"] = None       # yeni surec gibi davran
        esit(kimim(), "admin", "YENIDEN BASLATMADAN SONRA AYNI CEREZ GECERLI OLMALI")
        dogru(len(G.SESSIONS) >= 1, "oturum bellege geri alinmis olmali")
    finally: o.temizle()

@test("baska surecin yazdigi oturum taninir", "guvenlik")
def t_oturum_diskten_tazele():
    """Dosya yalnizca acilista okunuyordu: baska bir surecin yazdigi gecerli
    oturum icin calisan sunucu 401 donuyordu (canli sunucuda olculdu)."""
    o = Ortam()
    try:
        G1 = o.modul()                       # "calisan sunucu"
        G1.DEPO.kalicilari_yukle()
        G2 = o.modul()                       # baska surec
        tok = G2.new_session("admin", "10.0.0.5", kalici=True)
        dogru(tok not in G1.SESSIONS, "sunucunun belleginde henuz yok")
        dogru(G1.get_session(tok, "10.0.0.5") is not None,
              "diskteki gecerli oturum taninmali")
        # Ikinci cagri diski tekrar okumamali (damga degismedi)
        once = dict(G1._KALICI_DAMGA)
        dogru(G1.get_session(tok, "10.0.0.5") is not None, "hala gecerli olmali")
        esit(G1._KALICI_DAMGA, once, "damga degismediyse tekrar okunmamali")
        # Olmayan jeton icin de patlamamali
        dogru(G1.get_session("boyle-bir-jeton-yok", "10.0.0.5") is None, "bilinmeyen jeton None")
    finally: o.temizle()

@test("oturum adres baglama kipleri", "guvenlik")
def t_ip_baglama():
    o = Ortam()
    try:
        G = o.modul()
        for kip, ayni_ag, baska_ag in (("ip", False, False), ("ag", True, False), ("yok", True, True)):
            C = G.cfg(); C["session_ip_bind"] = kip; G.save_cfg(C)
            t = G.new_session("root", "192.168.2.10", kalici=True)
            dogru(G.get_session(t, "192.168.2.10") is not None, f"{kip}: ayni adres gecmeli")
            dogru((G.get_session(t, "192.168.2.77") is not None) == ayni_ag,
                  f"{kip}: ayni ag beklenen sonucu vermeli")
            dogru((G.get_session(t, "10.9.9.9") is not None) == baska_ag,
                  f"{kip}: baska ag beklenen sonucu vermeli")
        C = G.cfg(); C["session_ip_bind"] = "yok"; G.save_cfg(C)
        t = G.new_session("root", "192.168.2.10", kalici=False)
        dogru(G.get_session(t, "10.9.9.9") is None,
              "kalici olmayan oturum kip ne olursa olsun adrese bagli kalmali")
    finally: o.temizle()

@test("Rapor butonu sunucuda karsilik bulur", "rapor")
def t_rapor_eylemi():
    o = Ortam()
    try:
        o.plan(weekly_report=True, mail_to="")
        G = o.modul()
        c = G.run_action("report", "p1")
        dogru(c["msg"] != "bilinmeyen islem", "'report' tanimli olmali")
        dogru(not c["ok"] and "alici" in c["msg"], "alici yoksa net sebep donmeli")
        dogru(not G.run_action("report", "yok-boyle-plan")["ok"], "olmayan plan reddedilmeli")
        o.plan(weekly_report=False, mail_to="a@b.c")
        dogru("kapali" in G.run_action("report", "p1")["msg"], "rapor kapaliysa soylenmeli")
    finally: o.temizle()

@test("html mail Outlook uyumlu ve kacisli uretilir", "rapor")
def t_html_mail():
    o = Ortam()
    try:
        G = o.modul()
        govde = ("[OK] Test <plan> - basarili\n" + "=" * 40 + "\n\nOZET\n"
                 "  Zaman        : 2026-08-09 03:47:12\n"
                 "  Hedef        : gdrive:proxmox-yedek\n"
                 "  2026-08-09 03:12  vm-100     48.1 GiB  vzdump-qemu-100.vma.zst\n\n"
                 "UYARILAR\n  ! Kota %91.0 - esik %90 asildi.\n")
        h = G.mail_html(govde, "basarili", "konu")
        dogru(h.startswith("<!DOCTYPE html>"), "doctype olmali")
        dogru("<table" in h and "role=\"presentation\"" in h, "tablo tabanli olmali")
        dogru("flex" not in h and "grid-template" not in h, "Outlook flex/grid anlamaz")
        dogru("[if mso]" in h, "mso kosullu blogu olmali")
        dogru("&lt;plan&gt;" in h, "baslik HTML-kacisli olmali")
        dogru(h.count("<style") <= 1, "stil satir ici olmali")
        dogru("OZET" in h and "UYARILAR" in h, "bolumler tasinmali")
        dogru("Kota %91.0" in h, "uyari metni tasinmali")
        dogru("gdrive:proxmox-yedek" in h, "iki nokta iceren deger bozulmamali")
        for d, renk in (("HATA", "#b3261e"), ("atlandi", "#8a5a00")):
            dogru(renk in G.mail_html(govde, d, "k"), f"{d} rengi kullanilmali")
    finally: o.temizle()

def _saat_bolunmez(G, govde, kaynak):
    """Sinif denetimi: govdedeki her 'HH:MM' bir hucrede butun kalmali.
    Eski ayrac ilk ':'yi aliyordu; '21:00' iki sutuna bolunuyordu."""
    for satir in govde.split("\n"):
        for saat in re.findall(r"\d\d:\d\d(?::\d\d)?", satir):
            tip, sol, sag = G._mail_coz(satir)
            dogru(saat in sol or saat in sag,
                  f"{kaynak}: '{saat}' bolundu -> {tip} | {sol!r} | {sag!r}")

@test("mail satirindaki saat ayrac sanilip bolunmez", "rapor")
def t_mail_saat_bolunmez():
    o = Ortam()
    try:
        o.vzdump_seti("lxc-100", 0); o.vzdump_seti("qemu-122", 1)
        o.plan(); G = o.modul(); p = G.get_plan("p1")
        G.do_copy(p)
        snap = G.update_snapshot(p)
        govde, _ = G.build_run_mail(p, "basarili", "ozet", snap,
                                    {"trigger": "test", "dur": 5, "uploaded": 2})
        dogru("VM/CT BAZINDA SON YEDEK" in govde, "misafir bolumu uretilmeli")
        _saat_bolunmez(G, govde, "calisma maili")
        _saat_bolunmez(G, G.metni_cevir(govde), "calisma maili (en)")
        rapor, _ = G.build_report(p)
        _saat_bolunmez(G, rapor, "haftalik rapor")
        # bilinen etiket satirlari hala anahtar/deger olarak ayrilmali
        esit(G._mail_coz("  Zaman        : 2026-10-15 05:49:46"),
             ("satir", "Zaman", "2026-10-15 05:49:46"))
        esit(G._mail_coz("  Hedef        : sametdrive:proxmox-yedek"),
             ("satir", "Hedef", "sametdrive:proxmox-yedek"))
        esit(G._mail_coz("Log: /var/log/pve-gdrive.log")[0], "satir")
        esit(G._mail_coz("  lxc-100    2026-08-06 21:00   2 set")[0], "mono")
    finally: o.temizle()

@test("Drive zamani (UTC) yerel saate cevrilir", "rapor")
def t_drive_zamani_yerel():
    eski_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Istanbul"; time.tzset()
    o = Ortam()
    try:
        G = o.modul()
        esit(G.rclone_zaman_yerel("2026-10-14T18:53:49.123456789Z"), "2026-10-14 21:53:49")
        esit(G.rclone_zaman_yerel("2026-10-14T18:53:49Z"), "2026-10-14 21:53:49")
        esit(G.rclone_zaman_yerel("2026-10-14T21:53:49+03:00"), "2026-10-14 21:53:49")
        esit(G.rclone_zaman_yerel("2026-10-14T21:53:49"), "2026-10-14 21:53:49")
        esit(G.rclone_zaman_yerel(""), "")
        esit(G.rclone_zaman_yerel(None), "")
        # uctan uca: mailde gorunen saat dosya adindaki (yerel) saatle ayni olmali
        o.vzdump_seti("qemu-122", 0)
        o.plan(); p = G.get_plan("p1")
        G.do_copy(p); snap = G.update_snapshot(p)
        govde, _ = G.build_run_mail(p, "basarili", "ozet", snap, {"trigger": "test", "dur": 1})
        satir = next(l for l in govde.split("\n") if ".vma.zst" in l and "vzdump-" in l)
        m = re.search(r"(\d{4})_(\d\d)_(\d\d)-(\d\d)_(\d\d)_(\d\d)", satir)
        beklenen = "{}-{}-{} {}:{}:{}".format(*m.groups())
        dogru(beklenen in satir, f"mail saati dosya adiyla ayni olmali: {satir}")
    finally:
        o.temizle()
        if eski_tz is None: os.environ.pop("TZ", None)
        else: os.environ["TZ"] = eski_tz
        time.tzset()

def _sahte_set(misafir, gun_once, arsiv=True):
    from datetime import datetime, timedelta
    t = datetime.now() - timedelta(days=gun_once, hours=12)
    b = f"vzdump-{misafir}-{t:%Y_%m_%d-%H_%M_%S}"
    d = [{"Name": b + ".log", "Size": 1000}]
    if arsiv: d.append({"Name": b + ".tar.zst", "Size": 10**9})
    return d

@test("yalnizca log kalmis set gercek arsivi tabandan itip sildiremez", "retention")
def t_arsivsiz_set_taban():
    o = Ortam()
    try:
        o.plan(keep_days=3, keep_count=3); G = o.modul(); p = G.get_plan("p1")
        # en yeni 2 set arsivsiz (yukleme yarim kalmis), sonra 4 arsivli eski set
        files = (_sahte_set("lxc-101", 0, False) + _sahte_set("lxc-101", 1, False)
                 + sum((_sahte_set("lxc-101", g) for g in (10, 11, 12, 13)), []))
        silinen = {s["dt"] for s in G.budanacak_setler(p, files)}
        arsivli = sorted((s for s in G.collect_sets(files).values() if s["arsiv"]),
                         key=lambda s: s["epoch"], reverse=True)
        for s in arsivli[:3]:
            dogru(s["dt"] not in silinen, f"en yeni 3 arsivli set korunmali: {s['dt']}")
        esit(len(silinen), 1, "yalnizca 4. arsivli set silinmeli")
        # birlesim: eski kuralin tuttugu hicbir sey silinmez (rastgele senaryolar)
        import random
        rnd = random.Random(7)
        for _ in range(500):
            f = sum((_sahte_set("qemu-1", g, rnd.random() < .6)
                     for g in rnd.sample(range(40), rnd.randint(1, 12))), [])
            kc = rnd.randint(0, 5); kd = rnd.randint(0, 20)
            pp = dict(p, keep_count=kc, keep_days=kd)
            yeni = {s["base"] for s in G.budanacak_setler(pp, f)}
            sets = sorted(G.collect_sets(f).values(), key=lambda s: s["epoch"], reverse=True)
            cut = time.time() - kd * 86400
            eski = {s["base"] for i, s in enumerate(sets) if i >= kc and s["epoch"] < cut}
            dogru(yeni <= eski, f"yeni kural eskisinden fazla silmemeli: {yeni - eski}")
    finally: o.temizle()

@test("arsivsiz misafir raporda ayri uyari alir, yedek sayilmaz", "rapor")
def t_arsivsiz_rapor():
    o = Ortam()
    try:
        o.plan(keep_days=3, keep_count=3); G = o.modul(); p = G.get_plan("p1")
        gs = [{"guest": "lxc-100", "last": 0, "sets": 0, "arsivsiz": 2, "size": 2500},
              {"guest": "lxc-101", "last": int(time.time()) - 3600, "sets": 1, "arsivsiz": 1,
               "size": 10**9}]
        satirlar, eski, arsivsiz = G._bolum_misafirler(p, gs)
        esit(arsivsiz, ["lxc-100"]); esit(eski, [])
        dogru("ARSIV YOK" in satirlar[0] and "+2 log" in satirlar[0], satirlar[0])
        dogru("+1 log" in satirlar[1] and "ARSIV YOK" not in satirlar[1], satirlar[1])
        # guest_summary: mock Drive'da yalnizca log olan misafir
        o.dosya("vzdump-lxc-100-2026_08_06-21_00_07.log"); o.vzdump_seti("lxc-101", 0)
        G.do_copy(p)
        g = {x["guest"]: x for x in G.guest_summary(p)}
        esit((g["lxc-100"]["sets"], g["lxc-100"]["arsivsiz"]), (0, 1))
        esit(g["lxc-101"]["sets"], 1)
        snap = G.update_snapshot(p)
        govde, _ = G.build_run_mail(p, "basarili", "x", snap, {"trigger": "test", "dur": 1})
        dogru("yalnizca log kalanlar: lxc-100" in govde, "calisma mailinde uyari olmali")
        rapor, _ = G.build_report(p)
        dogru("lxc-100 icin Drive'da arsiv yok" in rapor, "haftalik raporda uyari olmali")
    finally: o.temizle()

@test("gecersiz dosya kalibi kaydedilmez, anlamli mesaj doner", "ayar")
def t_kalip_dogrulama():
    o = Ortam()
    try:
        G = o.modul()
        for k in ("dump_regex", "dump_yan_regex"):
            r = G.save_settings({k: "(bozuk"})
            dogru(not r["ok"] and k in r["msg"], f"{k}: {r}")
            dogru(not G.save_settings({k: "  "})["ok"], f"{k} bos reddedilmeli")
        dogru(G.save_settings({"dump_yan_regex": r"\.(log|notes|txt)$"})["ok"], "gecerli kalip")
        dogru(G.yan_dosya_mi("x.txt") and not G.yan_dosya_mi("x.tar.zst"), "kalip uygulanmali")
    finally: o.temizle()

@test("html mail duz metin alternatifi ile birlikte gider", "rapor")
def t_mail_multipart():
    o = Ortam()
    try:
        G = o.modul()
        yakalanan = {}
        class SahteSMTP:
            def __init__(self, *a, **k): pass
            def starttls(self): pass
            def login(self, *a): pass
            def send_message(self, msg): yakalanan["m"] = msg
            def quit(self): pass
        o.yamala(G.smtplib, "SMTP", SahteSMTP)
        C = G.cfg()
        C["smtp_profiles"] = [{"id": "s1", "name": "t", "host": "h", "port": 25,
                               "security": "none", "user": "", "pass": "",
                               "from": "a@b.c"}]
        G.save_cfg(C)
        dogru(G.send_mail("x@y.z", "konu", "BASLIK\n\nOZET\n  A : 1\n", "s1"), "mail gitmeli")
        m = yakalanan["m"]
        dogru(m.is_multipart(), "multipart olmali")
        tipler = [x.get_content_type() for x in m.walk()]
        dogru("text/plain" in tipler, "duz metin parcasi olmali")
        dogru("text/html" in tipler, "html parcasi olmali")
    finally: o.temizle()

@test("ileri tarihli yedek negatif yas gostermez", "rapor")
def t_negatif_yas():
    o = Ortam()
    try:
        o.plan(keep_days=99, keep_count=9)
        G = o.modul()
        ileri = time.time() + 3600            # bir saat sonrasi
        gs = [{"guest": "qemu-100", "last": int(ileri), "sets": 1, "size": 100}]
        satirlar, eski, _ = G._bolum_misafirler(G.get_plan("p1"), gs)
        dogru(not any(re.search(r"-[\d.]+ gun once", l) for l in satirlar),
              "negatif yas basilmamali: " + str(satirlar))
        dogru("0.0 gun once" in satirlar[0], "sifira kirpilmali: " + satirlar[0])
    finally: o.temizle()

@test("calisma maili detaylari icerir", "rapor")
def t_calisma_maili():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan()
        G = o.modul()
        G.do_copy(G.get_plan("p1"))
        snap = G.update_snapshot(G.get_plan("p1"))
        govde, n = G.build_run_mail(G.get_plan("p1"), "basarili", "ozet", snap,
                                    {"trigger": "test", "dur": 5, "uploaded": 1})
        for bolum in ["OZET", "YAPILANDIRMA", "DRIVE DURUMU", "UYARILAR"]:
            dogru(bolum in govde, f"'{bolum}' bolumu olmali")
        govde2, n2 = G.build_run_mail(G.get_plan("p1"), "HATA", "ozet", snap,
                                      {"trigger": "test", "dur": 5, "skipped": True})
        dogru("RETENTION CALISTIRILMADI" in govde2, "atlanan retention belirtilmeli")
        dogru(n2 > 0, "hata durumunda uyari uretilmeli")
    finally: o.temizle()

@test("bildirim secimleri dogru uygulanir", "rapor")
def t_bildirim():
    o = Ortam()
    try:
        o.plan(notify_success=True, notify_failure=False, notify_skipped=True)
        G = o.modul(); p = G.get_plan("p1")
        dogru(G.notify_wanted(p, "basarili"), "basarili acik")
        dogru(not G.notify_wanted(p, "HATA"), "hata kapali")
        dogru(G.notify_wanted(p, "atlandi"), "atlandi acik")
    finally: o.temizle()

# ============================ DIL ============================
@test("mail ve login Ingilizceye cevrilir", "dil")
def t_mail_ceviri():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["dil"] = "en"; o.yaz_cfg(c)
        o.vzdump_seti("qemu-100", 0)
        o.plan(); G = o.modul()
        G.do_copy(G.get_plan("p1"))
        snap = G.update_snapshot(G.get_plan("p1"))
        govde, _ = G.build_run_mail(G.get_plan("p1"), "basarili", "x", snap,
                                    {"trigger": "zamanlanmis", "dur": 5, "uploaded": 1})
        cev = G.metni_cevir(govde)
        for beklenen in ("SUMMARY", "CONFIGURATION", "DRIVE STATUS", "WARNINGS",
                         "scheduled", "days", "files"):
            dogru(beklenen in cev, f"'{beklenen}' cevrilmis metinde olmali")
        dogru("OZET" not in cev and "zamanlanmis" not in cev, "Turkce kalinti olmamali")
        for x in ("Sign in", "Username", "Password", "Remember me"):
            dogru(x in G.metni_cevir(G.LOGIN_HTML), f"login: {x}")
    finally: o.temizle()

@test("Turkce kipte metin degismeden kalir", "dil")
def t_turkce_kalir():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["dil"] = "tr"; o.yaz_cfg(c)
        o.plan(); G = o.modul()
        metin = "OZET\n  Zaman : 1\n  Yuklenen : 2 dosya"
        esit(G.metni_cevir(metin), metin, "Turkce kipte hicbir sey degismemeli")
    finally: o.temizle()

@test("hizalama ceviri sonrasi bozulmaz", "dil")
def t_hizalama():
    o = Ortam()
    try:
        c = o.oku_cfg(); c["dil"] = "en"; o.yaz_cfg(c)
        o.plan(); G = o.modul()
        cikti = G.metni_cevir("  Zaman        : a\n  Kalici silinen: b")
        iki_nokta = [l.index(":") for l in cikti.split("\n") if ":" in l]
        esit(len(set(iki_nokta)), 1, f"iki noktalar ayni sutunda olmali: {cikti!r}")
    finally: o.temizle()

# ============================ LOG AYRIMI ============================
@test("sistem ve plan loglari ayrilir", "log")
def t_log_ayrimi():
    o = Ortam()
    try:
        o.plan(); G = o.modul()
        G.log("sistem mesaji")
        G.log("plan mesaji", "p1")
        sistem = G.read_log("system"); plan = G.read_log("p1"); hepsi = G.read_log("all")
        dogru(any("sistem mesaji" in l for l in sistem), "sistem logunda olmali")
        dogru(not any("[p1]" in l for l in sistem), "sistem logunda plan satiri olmamali")
        dogru(any("plan mesaji" in l for l in plan), "plan logunda olmali")
        dogru(len(hepsi) >= len(sistem) + len(plan) - 1, "tumu ikisini de icermeli")
    finally: o.temizle()

# ============================ KESIF ============================
@test("klasor gezgini koklerin disina cikmaz", "kesif")
def t_gezgin():
    o = Ortam()
    try:
        G = o.modul()
        b = G.browse(o.dizin)
        esit(b["path"], o.dizin)
        dogru(any(d["name"] == "dump" for d in b["dirs"]), "alt klasor listelenmeli")
        esit(G.browse("/etc")["path"], o.dizin, "kok disina cikamamali")
        esit(G.browse("../../..")["path"], o.dizin, "gorece yol ile de cikamamali")
    finally: o.temizle()

@test("vzdump dosyalari taninir ve setlere ayrilir", "kesif")
def t_set_ayirma():
    o = Ortam()
    try:
        o.plan(); G = o.modul()
        dosyalar = [
            {"Name": "vzdump-qemu-100-2026_08_01-03_00_00.vma.zst", "Size": 10, "IsDir": False},
            {"Name": "vzdump-qemu-100-2026_08_01-03_00_00.log", "Size": 1, "IsDir": False},
            {"Name": "vzdump-lxc-201-2026_08_01-03_20_00.tar.zst", "Size": 5, "IsDir": False},
            {"Name": "alakasiz.txt", "Size": 1, "IsDir": False},
        ]
        setler = G.collect_sets(dosyalar)
        esit(len(setler), 2, "iki set olmali (alakasiz dosya sayilmamali)")
        qemu = [v for v in setler.values() if v["guest"] == "qemu-100"][0]
        esit(len(qemu["files"]), 2, "log dosyasi ayni sete ait olmali")
    finally: o.temizle()

# ============================ TYPESCRIPT ============================
@test("TypeScript strict modda hatasiz derlenir", "arayuz")
def t_tsc():
    tsc = os.path.join(KOK, "ui", "node_modules", ".bin", "tsc")
    if not os.path.exists(tsc):
        raise AssertionError("ATLA: npm install yapilmamis (cd ui && npm install)")
    r = subprocess.run([tsc, "--noEmit", "-p", os.path.join(KOK, "ui")],
                       capture_output=True, text=True)
    dogru(r.returncode == 0, "tsc hatalari:\n" + (r.stdout or r.stderr)[:600])

@test("gomulu arayuz guncel ve butun", "arayuz")
def t_bundle():
    o = Ortam()
    try:
        G = o.modul()
        dogru(len(G.HTML) > 50000, "arayuz gomulu olmali")
        for parca in ["wAdim", "w-ozet", "hesap-ekle-panel", "progBox", "bwAutoToggle"]:
            dogru(parca in G.HTML, f"'{parca}' gomulu arayuzde bulunmali (npm run build gerekebilir)")
        dogru("captcha" in G.LOGIN_HTML, "login sayfasi captcha icermeli")
    finally: o.temizle()

@test("ceviri cagrisi HTML'e sizmamis", "arayuz")
def t_ceviri_kacagi():
    """Toplu kelime degistirme bir donem C(...) cagrilarini metnin icine yazdi;
    arayuzde ekrana 'C(3 gun...' diye basiliyordu. Bir daha sessizce donmesin."""
    o = Ortam()
    try:
        G = o.modul()
        for desen, aciklama in (
            (r'>C\(', "HTML metninin icinde C( kalmis"),
            (r'title=C\(', "tirnaksiz title=C( ozniteligi"),
            (r'\bvC\(', "surum etiketine C( yapismis"),
            (r"^\s*\+ '\)<", "basibos kapanis parantezi ile baslayan HTML parcasi"),
        ):
            bulgu = re.findall(desen, G.HTML, re.M)
            dogru(not bulgu, f"{aciklama}: {bulgu[:3]}")
        # Ekrana basilan metinde ham fonksiyon cagrisi gorunmemeli
        for kotu in ["C(' + p.keep_days", '">C(', "vC('"]:
            dogru(kotu not in G.HTML, f"'{kotu}' arayuzde kalmamali")
    finally: o.temizle()

@test("sag tik menusu sistemi gomulu", "arayuz")
def t_sag_tik():
    o = Ortam()
    try:
        G = o.modul()
        for parca in ["menuKur", "sagTik", "ctx-oge", "planMenusu", "hesapMenusu",
                      "smtpMenusu", "logMenusu", "panoyaYaz", "dosyaIndir"]:
            dogru(parca in G.HTML, f"'{parca}' gomulu arayuzde bulunmali")
        for sec in ["data-plan", "data-hesap", "data-smtp"]:
            dogru(sec in G.HTML, f"'{sec}' menu hedefi isaretlenmeli")
        dogru("contextmenu" in G.HTML, "contextmenu dinleyicisi olmali")
        dogru("touchstart" in G.HTML, "dokunmatik uzun basma desteklenmeli")
    finally: o.temizle()

@test("F5 taslagi ve hata odaklama gomulu", "arayuz")
def t_f5_taslak():
    o = Ortam()
    try:
        G = o.modul()
        for parca in ["beforeunload", "taslakPlanla", "taslakSor", "taslakSil",
                      "hataOdakla", "ilkHataAlani"]:
            dogru(parca in G.HTML, f"'{parca}' gomulu arayuzde bulunmali")
        dogru('"password"' in G.HTML, "taslak sifre alanlarini disarida birakmali")
    finally: o.temizle()

@test("saklama ipuclari sabit gun sayisi icermez", "arayuz")
def t_saklama_ipucu():
    """Alanda 3 yazarken ipucu '14 gun' diyordu; metin artik degerden turetiliyor."""
    o = Ortam()
    try:
        G = o.modul()
        dogru("14 gün + günlük yedek" not in G.HTML, "sabit 14 gun ornegi kalmamali")
        for parca in ["eg-kd", "eg-kc", "eg-td", "saklamaIpucu"]:
            dogru(parca in G.HTML, f"'{parca}' bulunmali")
    finally: o.temizle()

@test("devre disi kontrolun gorunur karsiligi var", "arayuz")
def t_disabled_gorunur():
    """Sinif: bir kontrol JS ile kilitlenip CSS'te hicbir karsiligi olmayinca
    kullaniciya normal gorunur ve girdiyi sessizce reddeder. Bant genisligi
    "Hiz siniri" alani boyleydi: otomatik mod acikken disabled yapiliyordu ama
    stil sayfasinda tek bir :disabled kurali yoktu; ustelik `input{...}` acik
    background/color verdigi icin tarayicinin kendi soluk gorunumu de eziliyordu.
    Kural genel oldugu icin sonradan kilitlenen kontroller de kapsanir."""
    o = Ortam()
    try:
        G = o.modul()
        stil = re.search(r"<style>(.*?)</style>", G.HTML, re.S)
        dogru(stil is not None, "gomulu arayuzde <style> blogu olmali")
        css = stil.group(1)

        # 1) Kilitli kontrolun gorunumu degismeli
        for kural in ["input:disabled", "select:disabled", "textarea:disabled"]:
            dogru(kural in css, f"'{kural}' kurali olmali")
        dogru("button:disabled" in css or "button[disabled]" in css,
              "devre disi buton icin kural olmali")
        dogru("not-allowed" in css, "kilitli kontrolde imlec de kilidi anlatmali")

        # 2) Kilit, hata cercevesini bastirmali: .bad'den SONRA tanimlanmis olmali
        #    (esit ozgulluk -> sonra gelen kazanir).
        i_bad, i_dis = css.find("input.bad"), css.find("input:disabled")
        dogru(0 <= i_bad < i_dis, "input:disabled kurali input.bad'den sonra gelmeli")

        # 3) Kilidin NEDENI de soylenmeli, salt soluklastirma yeterli degil
        for parca in ["bw-kilit", "Otomatik mod açık.", "işaretini kaldır",
                      "kilitle(", 'kilitle("e-bw"']:
            dogru(parca in G.HTML, f"'{parca}' gomulu arayuzde bulunmali")

        # 4) Kilitli alana deger yazan on ayar butonlari da kapanmali
        dogru("bwsch-onayar" in G.HTML, "cizelge on ayar butonlari kimliklenmis olmali")
        dogru(re.search(r'bwsch-onayar"\)\.querySelectorAll\("button"\)', G.HTML),
              "on ayar butonlari otomatik modda devre disi birakilmali")
    finally: o.temizle()

@test("kaynak listesi dosyanin basina ne gelecegini soyler", "kaynak")
def t_kaynak_liste():
    """Sayilar degil dosyalar: yukleme secimi (skip_patterns + min_age) ile
    saklama secimi (dump_regex) AYRI kumelerdir. Desene uymayan dosya yuklenir
    ama do_prune onu hicbir zaman silmez -- liste bunu ayirt etmeli."""
    o = Ortam()
    try:
        G = o.modul()
        p = o.plan(skip_patterns=["*.dat"], min_age_min=10)
        G.load_cfg()
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst", 4096, yas_sn=7200)
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.dat", 512, yas_sn=7200)
        o.dosya("notlar.txt", 128, yas_sn=7200)          # kaliba uymaz
        o.dosya("taze.vma.zst", 256, yas_sn=60)          # min_age'den yeni
        r = G.kaynak_dosyalar(o.dump, p)
        dogru(r["ok"], "listeleme basarili olmali")
        d = {x["ad"]: x for x in r["dosyalar"]}
        dogru(len(d) == 4, f"4 dosya beklenir, {len(d)} geldi")

        dogru(d["vzdump-qemu-100-2026_08_08-03_00_00.vma.zst"]["durum"] == "yuklenir",
              "taninan yedek yuklenir olmali")
        dogru(d["vzdump-qemu-100-2026_08_08-03_00_00.vma.dat"]["durum"] == "atlanir",
              "*.dat deseni atlanmali")
        dogru(d["taze.vma.zst"]["durum"] == "bekler", "min_age'den yeni dosya beklemeli")

        # Asil ayrim: yuklenir ama saklama disi
        nt = d["notlar.txt"]
        dogru(nt["durum"] == "yuklenir", "kaliba uymayan dosya yine de yuklenir")
        dogru(not nt["dump"] and not nt["konf"], "notlar.txt saklama kumesinde olmamali")
        dogru("SAKLAMA DISI" in nt["neden"], f"saklama disi uyarisi olmali: {nt['neden']}")
        dogru(r["saklama_disi"] == 1, f"saklama disi sayaci 1 olmali, {r['saklama_disi']}")
        dogru(r["yuklenecek"] == 2, f"yuklenecek 2 olmali, {r['yuklenecek']}")

        # Saklama iddiasi olculur: do_prune gercekten notlar.txt'ye dokunmuyor mu?
        setler = G.collect_sets([{"Name": a, "Size": 1} for a in d])
        adlar = {f["name"] for st in setler.values() for f in st["files"]}
        dogru("notlar.txt" not in adlar, "collect_sets kaliba uymayani almamali")
    finally: o.temizle()

@test("kaynak listesi ucu gercek HTTP uzerinden calisir", "kaynak")
def t_kaynak_liste_ucu():
    """Birim testi yonlendirmeyi kanitlamaz: uc gercekten bagli mi, JSON donuyor
    mu, kok disi istek reddediliyor mu -- gercek sunucuya sorulur."""
    o = Ortam()
    try:
        o.plan(skip_patterns=["*.dat"], min_age_min=0)
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst", 2048, yas_sn=7200)
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.dat", 64, yas_sn=7200)
        o.dosya("notlar.txt", 32, yas_sn=7200)
        c = o.oku_cfg(); c["browse_roots"] = [o.dizin]; o.yaz_cfg(c)
        ist = o.sunucu()
        yol = ("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
               + "&plan=p1&skip=" + urllib.parse.quote("*.dat") + "&mage=0")
        j = json.load(ist.istek(yol))
        dogru(j["ok"], f"uc basarili donmeli: {j}")
        d = {x["ad"]: x["durum"] for x in j["dosyalar"]}
        dogru(d.get("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst") == "yuklenir",
              f"yedek dosyasi yuklenir olmali: {d}")
        dogru(d.get("vzdump-qemu-100-2026_08_08-03_00_00.vma.dat") == "atlanir",
              f"*.dat atlanmali: {d}")
        dogru(j["saklama_disi"] == 1, f"notlar.txt saklama disi sayilmali: {j['saklama_disi']}")

        # Kok disi bir yol istenirse liste degil, acik bir ret donmeli
        r = json.load(ist.istek("/api/kaynak-dosyalar?src=" + urllib.parse.quote("/etc")))
        dogru(not r["ok"] and "kok" in r["hata"].replace("ö", "o"),
              f"kok disi yol reddedilmeli: {r}")
    finally: o.temizle()

@test("kaynak listesi limiti parametrik ve bellegi sinirlar", "kaynak")
def t_kaynak_liste_limit():
    o = Ortam()
    try:
        G = o.modul()
        p = o.plan()
        G.load_cfg()
        for i in range(25): o.dosya(f"vzdump-qemu-{100+i}-2026_08_08-03_00_00.vma.zst", 64)
        r = G.kaynak_dosyalar(o.dump, p, limit=10)
        dogru(len(r["dosyalar"]) == 10, f"limit 10 olmali, {len(r['dosyalar'])} geldi")
        dogru(r["kirpildi"], "kirpildi bayragi kalkmali")
        dogru(r["toplam_dosya"] == 25, f"toplam yine 25 raporlanmali, {r['toplam_dosya']}")
        # Limit config'ten de gelmeli (sabit kodlanmis olmamali)
        c = o.oku_cfg(); c["kaynak_liste_limit"] = 3; o.yaz_cfg(c); G.load_cfg()
        dogru(len(G.kaynak_dosyalar(o.dump, p)["dosyalar"]) == 3, "limit config'ten okunmali")
    finally: o.temizle()

@test("kaynak listesi gezinti koklerinin disina cikmaz", "kaynak")
def t_kaynak_liste_kok():
    o = Ortam()
    try:
        G = o.modul(); G.load_cfg()
        dogru(G.kok_icinde_mi(o.dump), "kendi dizini kok icinde sayilmali")
        for disari in ("/etc", "/", o.dizin + "/../..", "/root"):
            dogru(not G.kok_icinde_mi(disari), f"{disari} kok disi sayilmali")
    finally: o.temizle()

@test("atlanacak desen tahmini gercek rclone ile ayni", "kaynak")
def t_desen_rclone_uyumu():
    """Arayuz 'bu dosya atlanir' diye yaziyor; karari rclone veriyor. Ikisi
    ayrisirsa arayuz yalan soyler. Gercek rclone varsa karsilastirilir.

    Not: Ortam PATH'e sahte rclone koyar; olcum GERCEK ikiliyle yapilmali,
    yoksa mock'un kurali olculur, urununki degil."""
    gercek = None
    for aday in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
        if os.path.exists(aday): gercek = aday; break
    if not gercek:
        print("      (gercek rclone yok, karsilastirma atlandi)")
        return
    o = Ortam()
    try:
        G = o.modul()
        adlar = ["vzdump-qemu-100-2026_08_08-03_00_00.vma.zst",
                 "vzdump-qemu-100-2026_08_08-03_00_00.vma.dat",
                 "notlar.txt", "gecici.tmp", "yarim.part", "arsiv.tar.gz"]
        kaynak = os.path.join(o.dizin, "dk"); hedef = os.path.join(o.dizin, "dh")
        os.makedirs(kaynak, exist_ok=True)
        for a in adlar:
            with open(os.path.join(kaynak, a), "wb") as f: f.write(b"x" * 16)
        for desenler in ([], ["*.dat"], ["*.tmp"], ["*.dat", "*.tmp", "*.part"], ["*.log"]):
            shutil.rmtree(hedef, ignore_errors=True); os.makedirs(hedef)
            args = [gercek, "copy", kaynak, hedef, "-q"]
            for d in desenler: args += ["--exclude", d]
            subprocess.run(args, check=True)
            kopyalanan = set(os.listdir(hedef))
            for a in adlar:
                tahmin = bool(G._desen_uyar(a, desenler)[0])
                dogru(tahmin == (a not in kopyalanan),
                      f"desen {desenler} / {a}: tahmin={tahmin} rclone={a not in kopyalanan}")
    finally: o.temizle()

@test("dahil etme filtresi: liste ne yuklenecegini dosya dosya gosterir", "kaynak")
def t_dahil_filtresi_liste():
    """Filtre acikken kullanici 'hangi dosyalar gidecek' sorusunu listeden
    cevaplayabilmeli. Filtre disi kalanlar gizlenmez, isaretlenir."""
    o = Ortam()
    try:
        G = o.modul()
        p = o.plan(skip_patterns=["*.dat"], min_age_min=0, include_patterns=["*100*"])
        G.load_cfg()
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst", 4096, yas_sn=7200)
        o.dosya("vzdump-qemu-101-2026_08_08-03_00_00.vma.zst", 4096, yas_sn=7200)
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.dat", 512, yas_sn=7200)
        o.dosya("notlar.txt", 128, yas_sn=7200)
        r = G.kaynak_dosyalar(o.dump, p)
        d = {x["ad"]: x for x in r["dosyalar"]}
        dogru(len(d) == 4, f"4 dosyanin tamami listelenmeli, {len(d)} geldi")
        dogru(d["vzdump-qemu-100-2026_08_08-03_00_00.vma.zst"]["durum"] == "yuklenir",
              "desene uyan dosya yuklenir olmali")
        dogru(d["vzdump-qemu-101-2026_08_08-03_00_00.vma.zst"]["durum"] == "filtre_disi",
              "desene uymayan dosya filtre_disi olmali")
        dogru(d["notlar.txt"]["durum"] == "filtre_disi", "filtre disi kalan digeri de isaretlenmeli")
        # Atlama kurallari dahil etme kurallarindan ONCE gelir: *100*'e uysa da .dat atlanir
        dogru(d["vzdump-qemu-100-2026_08_08-03_00_00.vma.dat"]["durum"] == "atlanir",
              "atlama deseni dahil etme filtresinden once gelmeli")
        dogru(r["filtre_disi"] == 2, f"filtre_disi sayaci 2 olmali, {r['filtre_disi']}")
        dogru(r["yuklenecek"] == 1, f"yuklenecek 1 olmali, {r['yuklenecek']}")
        dogru(r["filtre_acik"] is True, "filtre acik bayragi bildirilmeli")

        # Filtre bosken hicbir sey elenmez
        p2 = o.plan(skip_patterns=["*.dat"], min_age_min=0, include_patterns=[])
        r2 = G.kaynak_dosyalar(o.dump, p2)
        dogru(r2["filtre_disi"] == 0, "filtre bosken filtre_disi olmamali")
        dogru(r2["yuklenecek"] == 3, f"filtre bosken 3 dosya yuklenmeli, {r2['yuklenecek']}")
    finally: o.temizle()

@test("dahil etme filtresi tahmini gercek rclone ile ayni", "kaynak")
def t_dahil_filtresi_rclone_uyumu():
    """Bu testin asil isi bir tuzagi bekcilemek.

    Olculdu 2026-08-09: --include ile --exclude birlikte verilince rclone sirayi
    belirsiz sayiyor ve *.tmp dosyasi filtreden GECIYOR. Yani "sadece 100'u yedekle"
    diyen bir kullanici, yazilmakta olan yarim bir dosyayi Drive'a gonderebilirdi.
    Urun bu yuzden --filter kullaniyor; burada gercek rclone ile dogrulanir."""
    gercek = None
    for aday in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
        if os.path.exists(aday): gercek = aday; break
    if not gercek:
        print("      (gercek rclone yok, karsilastirma atlandi)")
        return
    o = Ortam()
    try:
        G = o.modul()
        adlar = ["vzdump-qemu-100-2026_08_08-03_00_00.vma.zst",
                 "vzdump-qemu-101-2026_08_08-03_00_00.vma.zst",
                 "vzdump-lxc-100-2026_08_08-04_00_00.tar.zst",
                 "vzdump-qemu-100-2026_08_09-03_00_00.vma.dat",
                 "vzdump-qemu-100-yarim.tmp", "notlar.txt"]
        kaynak = os.path.join(o.dizin, "dk"); hedef = os.path.join(o.dizin, "dh")
        os.makedirs(kaynak, exist_ok=True)
        for a in adlar:
            with open(os.path.join(kaynak, a), "wb") as f: f.write(b"x" * 16)
        senaryolar = [
            (["*.dat", "*.tmp"], []),
            (["*.dat", "*.tmp"], ["*100*"]),
            (["*.dat", "*.tmp"], ["*100*", "*101*"]),
            (["*.dat", "*.tmp"], ["vzdump-qemu-*"]),
            ([], ["*100*"]),
        ]
        for atla, dahil in senaryolar:
            shutil.rmtree(hedef, ignore_errors=True); os.makedirs(hedef)
            p = {"skip_patterns": atla, "include_patterns": dahil}
            args = [gercek, "copy", kaynak, hedef, "-q"] + G.filtre_kurallari(p)
            subprocess.run(args, check=True)
            kopyalanan = set(os.listdir(hedef))
            # 1) Yarim dosya asla gecmemeli
            if "*.tmp" in atla:
                dogru("vzdump-qemu-100-yarim.tmp" not in kopyalanan,
                      f"atla={atla} dahil={dahil}: yarim .tmp dosyasi kopyalandi")
            # 2) Arayuzun tahmini rclone'un kararina esit olmali
            for a in adlar:
                uyar = bool(G._desen_uyar(a, atla)[0])
                icinde = True if not dahil else bool(G._dahil_uyar(a, dahil)[0])
                tahmin = (not uyar) and icinde
                dogru(tahmin == (a in kopyalanan),
                      f"atla={atla} dahil={dahil} / {a}: tahmin={tahmin} rclone={a in kopyalanan}")
    finally: o.temizle()

@test("dahil etme filtresi HTTP ucundan canli onizlenebilir", "kaynak")
def t_dahil_filtresi_ucu():
    """Filtre plan kaydedilmeden denenebilmeli: kullanici desen yazip listeyi
    aninda gorur, sonra kaydeder. Uc formdan gelen deseni kullanmazsa onizleme
    kayitli eski desene gore etiketlenir ve kullaniciya yanlis sey gosterilir."""
    o = Ortam()
    try:
        o.plan(skip_patterns=["*.dat"], min_age_min=0)     # planda dahil filtresi YOK
        o.dosya("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst", 2048, yas_sn=7200)
        o.dosya("vzdump-qemu-101-2026_08_08-03_00_00.vma.zst", 2048, yas_sn=7200)
        o.dosya("vzdump-qemu-100-2026_08_09-03_00_00.vma.dat", 64, yas_sn=7200)
        c = o.oku_cfg(); c["browse_roots"] = [o.dizin]; o.yaz_cfg(c)
        ist = o.sunucu()
        taban = ("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
                 + "&plan=p1&skip=" + urllib.parse.quote("*.dat") + "&mage=0")

        j = json.load(ist.istek(taban + "&inc=" + urllib.parse.quote("*100*")))
        dogru(j["ok"], f"uc basarili donmeli: {j}")
        d = {x["ad"]: x["durum"] for x in j["dosyalar"]}
        dogru(d.get("vzdump-qemu-100-2026_08_08-03_00_00.vma.zst") == "yuklenir",
              f"filtreye uyan yuklenir olmali: {d}")
        dogru(d.get("vzdump-qemu-101-2026_08_08-03_00_00.vma.zst") == "filtre_disi",
              f"filtreye uymayan filtre_disi olmali: {d}")
        dogru(d.get("vzdump-qemu-100-2026_08_09-03_00_00.vma.dat") == "atlanir",
              f"atlama deseni filtreden once gelmeli: {d}")
        dogru(j["filtre_acik"] and j["filtre_disi"] == 1, f"filtre ozeti yanlis: {j}")
        # Filtre disi dosya listeden GIZLENMEZ; kullanici neyin disarida kaldigini gormeli
        dogru(len(j["dosyalar"]) == 3, f"3 dosyanin tamami listelenmeli: {len(j['dosyalar'])}")

        # Secici HTTP ucundan beslenir: plan kaydedilmeden de misafirler gelmeli
        m = {g["ad"]: g for g in j["misafirler"]}
        dogru(set(m) == {"qemu-100", "qemu-101"}, f"misafir ozeti eksik: {sorted(m)}")
        dogru(m["qemu-100"]["secili"] and not m["qemu-101"]["secili"],
              f"secim durumu ucten yanlis geldi: {[(k, v['secili']) for k, v in m.items()]}")
        dogru(m["qemu-100"]["desen"] == "vzdump-qemu-100-*",
              f"secici deseni yanlis: {m['qemu-100']['desen']}")

        # Filtre bos gonderilirse plandaki gibi davranilmali (hicbir sey elenmez)
        j2 = json.load(ist.istek(taban + "&inc="))
        dogru(not j2.get("filtre_acik"), f"bos filtre acik sayilmamali: {j2.get('filtre_acik')}")
        dogru(j2["yuklenecek"] == 2, f"bos filtrede 2 dosya yuklenmeli: {j2['yuklenecek']}")
    finally: o.temizle()

# ============================ BUDANAN / YAS SINIRI ============================
def _dongu_kur(o, gun_sayisi=4):
    """Canlidaki durum: diskte misafir basina 4 set (Proxmox keep-daily=4),
    Drive'da 3 tutulur. En eski set Drive'dan silinir ama diskte durur."""
    for g in range(gun_sayisi):
        o.vzdump_seti("qemu-105", g); o.vzdump_seti("lxc-103", g, "tar.zst")
    return o.plan(keep_days=1, keep_count=3, drive_trash_days=0)

@test("saklamayla silinen yedek diskte dursa da TEKRAR YUKLENMEZ", "budanan")
def t_budanan_dongu():
    """Olculdu 2026-10-15 (canli ayarlar: Drive keep 3 gun/3 set, Proxmox keep-daily=4):
    Drive'dan silinen en eski set diskte durdugu icin sonraki kosuda bastan
    yukleniyor ve ayni kosunun budamasi onu yine cope atiyordu (~45 GB / tur).
    Mock eskiden copteki dosyayi 'var' sayip atliyordu; dongu testte gorunmuyordu."""
    o = Ortam()
    try:
        _dongu_kur(o)
        G = o.modul()
        G.do_run("p1", "test")
        en_eski = sorted(x for x in os.listdir(o.dump))[:1] + \
                  sorted(x for x in os.listdir(o.dump) if "lxc" in x)[:1]
        for a in en_eski:
            dogru(a not in o.drive(), f"ilk kosuda en eski set budanmaliydi: {a}")
        dogru(set(en_eski) <= set(G.budanan_oku(G.get_plan("p1"))),
              f"budanan kaydi tutulmali: {G.budanan_oku(G.get_plan('p1'))}")
        args_dosyasi = os.path.join(o.dizin, "args.log"); os.environ["MOCK_ARGS"] = args_dosyasi
        # Ikinci kosu: copte bekleyen dosya Drive'da GORUNMEZ; kayit olmasa yeniden yuklenirdi.
        G.do_run("p1", "test")
        for a in en_eski:
            dogru(a not in o.drive(), f"budanan set yeniden yuklendi: {a}")
        with open(args_dosyasi) as f:
            kopya = [l for l in f if l.startswith("copy ")]
        dogru(kopya and all(f"- /{a}" in kopya[-1] for a in en_eski),
              f"budanan adlar rclone filtresine yazilmali: {kopya[-1:]}")
        # Cop kalici bosaltilip drive_trash kaydi dussun: dongu yine GELMEMELI.
        G.do_purge_trash(G.get_plan("p1"))
        dogru(not G.pstate(G.read_state(), "p1")["drive_trash"], "cop kaydi bosalmaliydi")
        G.do_run("p1", "test")
        for a in en_eski:
            dogru(a not in o.drive(), f"cop bosaltildiktan sonra yeniden yuklendi: {a}")
            esit(o.yukleme_sayisi(a), 1, f"{a} uc kosuda yalnizca BIR kez yuklenmeli")
        # Yeni yedekler etkilenmez
        esit(len(o.drive()), 6, "misafir basina 3 set Drive'da kalmali")
    finally: o.temizle()

@test("olcum kontrolu: kayit kapatilinca mock donguyu GERCEKTEN gosteriyor", "budanan")
def t_budanan_olcum_kontrolu():
    """Yukaridaki test ancak mock donguyu gosterebiliyorsa bir sey olcer.
    Kayit devre disi birakilinca dongu gorunmuyorsa test bos calisiyor demektir."""
    o = Ortam()
    try:
        _dongu_kur(o)
        G = o.modul()
        G.budanan_ayikla = lambda p: set()        # eski davranis
        G.do_run("p1", "test")
        en_eski = sorted(os.listdir(o.dump))[0]
        dogru(en_eski not in o.drive(), "ilk kosuda budanmaliydi")
        esit(o.yukleme_sayisi(en_eski), 1, "ilk kosuda bir kez yuklenmeli")
        G.do_run("p1", "test")
        esit(o.yukleme_sayisi(en_eski), 2,
             "kayit yokken dosya YENIDEN YUKLENMELIYDI -- mock donguyu gostermiyor, test bos")
    finally: o.temizle()

@test("budanan kaydi hedef basina, kaynaktan kalkan ad duser, okuma hatasi silmez", "budanan")
def t_budanan_kayit():
    o = Ortam()
    try:
        o.plan(keep_days=1, keep_count=0)        # kayittaki set bugunku kuralla da silinir
        G = o.modul()
        p = G.get_plan("p1")
        a1 = o.dosya("vzdump-qemu-100-2026_10_10-21_00_00.vma.zst")
        G.budanan_ekle(p, ["vzdump-qemu-100-2026_10_10-21_00_00.vma.zst", "diskte-yok.vma.zst"])
        # Yedek hedef birincilin budamasindan etkilenmemeli
        dogru(not G.budanan_oku(dict(p, remote="yedek:hedef")),
              "baska hedefin kaydi bos olmali")
        # Kaynak okunamazsa hicbir kayit dusurulmez
        esit(G.budanan_ayikla(dict(p, src_dir=os.path.join(o.dizin, "yok"))),
             {"vzdump-qemu-100-2026_10_10-21_00_00.vma.zst", "diskte-yok.vma.zst"},
             "okuma hatasinda kayit korunmali")
        esit(len(G.budanan_oku(p)), 2, "okuma hatasi kaydi silmemeli")
        # Diskte olmayan ad duser (sinirsiz buyume yok)
        esit(G.budanan_ayikla(p), {"vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"}, "ayiklama")
        esit(set(G.budanan_oku(p)), {"vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"},
             "diskte olmayan ad kayittan dusmeli")
        # USB disk bagli degil: baglama noktasi BOS bir dizin. Kayit silinmemeli,
        # yoksa disk donunce budanan setler yeniden yuklenir.
        os.remove(a1)
        esit(G.budanan_ayikla(p), {"vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"},
             "bos klasor (bagli olmayan disk) kaydi silmemeli")
        esit(len(G.budanan_oku(p)), 1, "bos klasorde kayit korunmali")
        # Klasorde baska dosyalar var ama bu ad yok: o zaman gercekten gitmistir
        o.dosya("vzdump-qemu-100-2026_10_15-21_00_00.vma.zst")
        esit(G.budanan_ayikla(p), set(), "dosya silinince kayit bosalmali")
        # Paylasilan varsayilan sozluk kirlenmemeli (pstate sig kopya yapar)
        dogru("budanan" not in G.EMPTY_PLAN_STATE, "EMPTY_PLAN_STATE kirlendi")
    finally: o.temizle()

@test("yas siniri: liste son N gunden eskiyi 'eski' diye isaretler", "budanan")
def t_yas_siniri_liste():
    o = Ortam()
    try:
        p = o.plan(min_age_min=10, max_age_days=2)
        G = o.modul()
        o.dosya("vzdump-qemu-100-2026_10_14-21_00_00.vma.zst", yas_sn=6 * 3600)
        o.dosya("vzdump-qemu-100-2026_10_13-21_00_00.vma.zst", yas_sn=30 * 3600)
        o.dosya("vzdump-qemu-100-2026_10_11-21_00_00.vma.zst", yas_sn=3 * 86400)
        o.dosya("vzdump-qemu-100-taze.vma.zst", yas_sn=60)
        r = G.kaynak_dosyalar(o.dump, G.get_plan("p1"))
        d = {x["ad"]: x["durum"] for x in r["dosyalar"]}
        esit(d["vzdump-qemu-100-2026_10_14-21_00_00.vma.zst"], "yuklenir", "6 saatlik")
        esit(d["vzdump-qemu-100-2026_10_13-21_00_00.vma.zst"], "yuklenir", "30 saatlik")
        esit(d["vzdump-qemu-100-2026_10_11-21_00_00.vma.zst"], "eski", "3 gunluk")
        esit(d["vzdump-qemu-100-taze.vma.zst"], "bekler", "min_age hala once isler")
        esit((r["yas_disi"], r["yuklenecek"], r["max_gun"]), (1, 2, 2.0), "ozet")
        # Misafir ozeti gercek yuklenecegi sayar
        m = {g["ad"]: g for g in r["misafirler"]}
        esit(m["qemu-100"]["yuklenir"], 2, "misafir ozeti yas sinirini hesaba katmali")
        # 0 = sinir yok
        r0 = G.kaynak_dosyalar(o.dump, dict(G.get_plan("p1"), max_age_days=0))
        esit((r0["yas_disi"], r0["yuklenecek"]), (0, 3), "0 iken sinir olmamali")
        # Bozuk deger 500 uretmemeli
        dogru(G.kaynak_dosyalar(o.dump, dict(p, max_age_days="abc"))["ok"], "bozuk deger")
        # Uctan canli onizleme (plan kaydedilmeden)
        c = o.oku_cfg(); c["browse_roots"] = [o.dizin]; o.yaz_cfg(c)
        ist = o.sunucu()
        j = json.load(ist.istek("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
                                + "&plan=p1&mxage=1"))
        esit((j["yas_disi"], j["yuklenecek"]), (2, 1), f"uc mxage'i kullanmali: {j.get('yas_disi')}")
        j0 = json.load(ist.istek("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
                                 + "&plan=p1&mxage=&mage="))
        esit(j0["yas_disi"], 0, "bos mxage = sinir yok")
        # Bos mage kayitli min_age_min'i (10 dk) EZMEMELI: taze dosya hala bekler
        d0 = {x["ad"]: x["durum"] for x in j0["dosyalar"]}
        esit(d0["vzdump-qemu-100-taze.vma.zst"], "bekler", "bos mage kayitli degeri korumali")
        # Ayni kokten: kayitli dahil deseni varken kutu bosaltilinca onizleme filtresiz olmali
        c = o.oku_cfg(); c["plans"][0]["include_patterns"] = ["*999*"]; o.yaz_cfg(c); ist.G.cfg(force=True)
        j1 = json.load(ist.istek("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
                                 + "&plan=p1&mxage=&inc="))
        dogru(not j1["filtre_acik"], "bos inc kayitli desenin yerine gecmeli (filtre yok)")
    finally: o.temizle()

@test("onizleme yuklenecek / eski / budanan BOYUTUNU soyler", "budanan")
def t_yas_boyut_ozeti():
    """Urun sahibi 2026-10-15: 'son 1 gunu seciyorum, kac GB yukleyecegini soylemiyor.'"""
    o = Ortam()
    try:
        o.plan(min_age_min=10, max_age_days=1, keep_days=1, keep_count=0)
        G = o.modul()
        o.dosya("vzdump-qemu-100-2026_10_14-21_00_00.vma.zst", 3000, yas_sn=6 * 3600)
        o.dosya("vzdump-qemu-100-2026_10_14-21_00_00.vma.zst.notes", 5, yas_sn=6 * 3600)
        o.dosya("vzdump-qemu-100-2026_10_12-21_00_00.vma.zst", 2000, yas_sn=54 * 3600)
        o.dosya("vzdump-qemu-100-2026_10_10-21_00_00.vma.zst", 700, yas_sn=100 * 3600)
        G.budanan_ekle(G.get_plan("p1"), ["vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"])
        r = G.kaynak_dosyalar(o.dump, G.get_plan("p1"))
        esit((r["yuklenecek"], r["yuk_boyut"]), (2, 3005), "yuklenecek boyut")
        esit((r["yas_disi"], r["yas_disi_boyut"]), (1, 2000), "eski boyut")
        esit((r["budanan"], r["budanan_boyut"]), (1, 700), "budanan boyut")
        m = {g["ad"]: g for g in r["misafirler"]}["qemu-100"]
        esit((m["boyut"], m["yuk_boyut"]), (5705, 3005), "misafir karti giden boyutu bilmeli")
        dogru('id="e-mxage-ozet"' in G.HTML and "function yasOzetCiz" in G.HTML,
              "yas alaninin altinda boyut ozeti gomulu olmali")
        dogru("en fazla gidecek miktar" in G.HTML, "ust sinir oldugu soylenmeli")
    finally: o.temizle()

@test("yas siniri ve budanan tahmini GERCEK rclone ile ayni", "budanan")
def t_yas_budanan_rclone_uyumu():
    """Arayuzun 'yuklenir / eski / budandi' tahmini, rclone'un fiili kararina
    esit olmali. Kacirma da burada sinanir: adinda [ ] * olan dosya, kacirilmazsa
    baska dosyalari da dislar."""
    gercek = None
    for aday in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
        if os.path.exists(aday): gercek = aday; break
    if not gercek:
        raise AssertionError("ATLA: gercek rclone yok, karsilastirma yapilamadi")
    o = Ortam()
    try:
        G = o.modul()
        hedef = os.path.join(o.dizin, "dh")
        yaslar = {"vzdump-qemu-100-2026_10_14-21_00_00.vma.zst": 6 * 3600,
                  "vzdump-qemu-100-2026_10_13-21_00_00.vma.zst": 30 * 3600,
                  "vzdump-qemu-100-2026_10_12-21_00_00.vma.zst": 54 * 3600,
                  "vzdump-qemu-100-2026_10_11-21_00_00.vma.zst": 78 * 3600,
                  "elle [1].vma.zst": 7200, "elle 1.vma.zst": 7200, "elle *.vma.zst": 7200,
                  "yarim.tmp": 7200, "taze.vma.zst": 60}
        for a, y in yaslar.items(): o.dosya(a, 16, yas_sn=y)
        senaryolar = [
            (0, []), (1, []), (2, []),
            (3, ["vzdump-qemu-100-2026_10_13-21_00_00.vma.zst"]),
            (0, ["elle [1].vma.zst", "elle *.vma.zst"]),
        ]
        for gun, budanan in senaryolar:
            shutil.rmtree(hedef, ignore_errors=True); os.makedirs(hedef)
            p = {"id": "p1", "remote": "gdrive:hedef", "skip_patterns": ["*.tmp"],
                 "include_patterns": [], "min_age_min": 10, "max_age_days": gun,
                 "keep_days": 0, "keep_count": 0}       # kayit bugunku kuralla da gecerli
            # do_copy ile ayni yol: kayit once budanan_gecerli'den gecer
            G.budanan_oku = lambda _p, b=budanan: {x: 0 for x in b}
            gecerli = set(G.budanan_gecerli(p, G.budanan_oku(p), set(os.listdir(o.dump))))
            subprocess.run([gercek, "copy", o.dump, hedef, "-q"]
                           + G.filtre_kurallari(p, gecerli) + G.yas_kurallari(p), check=True)
            kopyalanan = set(os.listdir(hedef))
            tahmin = {x["ad"] for x in G.kaynak_dosyalar(o.dump, p)["dosyalar"]
                      if x["durum"] == "yuklenir"}
            esit(tahmin, kopyalanan, f"gun={gun} budanan={budanan}: tahmin != rclone")
        # Kacirma: ozel karakterli ad YALNIZCA kendisini dislar (gercek rclone)
        shutil.rmtree(hedef, ignore_errors=True); os.makedirs(hedef)
        subprocess.run([gercek, "copy", o.dump, hedef, "-q"]
                       + G.filtre_kurallari({}, {"elle [1].vma.zst", "elle *.vma.zst"}), check=True)
        k = set(os.listdir(hedef))
        dogru("elle [1].vma.zst" not in k and "elle *.vma.zst" not in k, f"kacirilan adlar dislanmadi: {k}")
        dogru("elle 1.vma.zst" in k, "kacirma baska dosyayi da dislamamali ('[1]' sinif olarak okunmamali)")
    finally: o.temizle()

@test("budanan filtresi GERCEK rclone'da yalnizca o dosyayi dislar (sabitleme, bosluk)", "budanan")
def t_budanan_filtre_guvenligi():
    """Guvenlik incelemesi 2026-10-15: kural sabitlenmemisti (alt klasordeki ayni
    adli dosya da dislaniyordu) ve rclone kural sonundaki boslugu kirpiyordu
    ("X.vma " budaninca "X.vma" disarida kaliyordu)."""
    gercek = None
    for aday in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
        if os.path.exists(aday): gercek = aday; break
    if not gercek:
        raise AssertionError("ATLA: gercek rclone yok")
    o = Ortam()
    try:
        G = o.modul()
        ad = "vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"
        o.dosya(ad, 16); o.dosya(ad[:-4], 16)                  # ".vma" -- ayri dosya
        os.makedirs(os.path.join(o.dump, "arsiv"))
        with open(os.path.join(o.dump, "arsiv", ad), "wb") as f: f.write(b"x")
        hedef = os.path.join(o.dizin, "dh"); os.makedirs(hedef)
        p = {"skip_patterns": [], "include_patterns": []}
        subprocess.run([gercek, "copy", o.dump, hedef, "-q"] + G.filtre_kurallari(p, {ad}), check=True)
        dogru(ad not in os.listdir(hedef), "budanan dosya dislanmali")
        dogru(os.path.exists(os.path.join(hedef, "arsiv", ad)),
              "alt klasordeki ayni adli dosya DISLANMAMALI (kural koke sabitli olmali)")
        # Sonu bosluklu ad kayda girmez; girseydi rclone kirpip "X.vma"yi dislardi
        bosluklu = ad[:-4] + " "
        dogru(not G.budanan_ad_guvenli(bosluklu), "sonu bosluklu ad guvensiz sayilmali")
        for kotu in ("a\nb", "a/b", "", " a"):
            dogru(not G.budanan_ad_guvenli(kotu), f"guvensiz ad kabul edildi: {kotu!r}")
        args = G.filtre_kurallari(p, {bosluklu, ad})
        dogru(not any(a.rstrip() != a for a in args), f"sonu bosluklu kural uretildi: {args}")
        o.plan(); pl = G.get_plan("p1")
        G.budanan_ekle(pl, [bosluklu, ad])
        esit(set(G.budanan_oku(pl)), {ad}, "kayda yalnizca guvenli ad girmeli")
    finally: o.temizle()

@test("sonsuz/gecersiz yas degerleri cokertmez; kopya istisnasi sonraki hedefe gecer", "budanan")
def t_sonsuz_degerler():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        for k in ("min_age_min", "max_age_days", "vzdump_wait_min"):
            for v in (float("inf"), float("nan"), 1e999, -5, "abc"):
                o.plan(**{k: v}); G = o.modul()
                x = G.get_plan("p1")[k]
                dogru(isinstance(x, float) and x == x and x != float("inf") and x >= 0,
                      f"{k}={v!r} -> {x!r}")
                G.yas_kurallari(G.get_plan("p1"))          # patlamamali
        o.plan(); G = o.modul()
        r = G.kaynak_dosyalar(o.dump, dict(G.get_plan("p1"), max_age_days=float("inf"),
                                            min_age_min=float("nan")))
        json.loads(json.dumps(r, allow_nan=False))         # gecerli JSON olmali
        # Hedef dongusu: birincilde istisna -> yedek hedef denenir, silme yok
        o.plan(yedek_hedefler=["gdrive:yedek"]); G = o.modul()
        gercek_copy = G.do_copy
        def bozuk(p):
            if p["remote"] == "gdrive:hedef": raise OverflowError("deneme")
            return gercek_copy(p)
        G.do_copy = bozuk
        ok, n, _, aktif, den = G._asama_kopyala(G.get_plan("p1"), "p1")
        dogru(ok and aktif == "gdrive:yedek", f"yedek hedefe gecilmeliydi: {ok} {aktif} {den}")
    finally: o.temizle()

@test("saklama gevsetilince budanan set YENIDEN YUKLENIR (kayit kalici degil)", "budanan")
def t_budanan_kural_gevserse():
    """Inceleme 2026-10-15 #2: keep yanlislikla dusurulup geri alinsa, arada
    budanan setler diskte durdugu halde bir daha hic yuklenmiyordu."""
    o = Ortam()
    try:
        _dongu_kur(o)                                     # keep_days=1, keep_count=3, 4 set
        G = o.modul()
        G.do_run("p1", "test")
        en_eski = sorted(os.listdir(o.dump))[0]
        dogru(en_eski not in o.drive() and en_eski in G.budanan_oku(G.get_plan("p1")),
              "on kosul: en eski set budanmis ve kayitli olmali")
        # Onizleme bugunku kuralla 'Drive'da silindi' der
        d = {x["ad"]: x["durum"] for x in G.kaynak_dosyalar(o.dump, G.get_plan("p1"))["dosyalar"]}
        esit(d[en_eski], "budandi", "kural ayniyken onizleme budandi demeli")
        # Kural gevsedi: 4 set tutulur
        c = o.oku_cfg(); c["plans"][0]["keep_count"] = 4; o.yaz_cfg(c); G.cfg(force=True)
        d = {x["ad"]: x["durum"] for x in G.kaynak_dosyalar(o.dump, G.get_plan("p1"))["dosyalar"]}
        esit(d[en_eski], "yuklenir", "kural gevseyince onizleme yuklenir demeli")
        G.do_run("p1", "test")
        dogru(en_eski in o.drive(), "kural gevseyince budanan set YENIDEN yuklenmeliydi")
        esit(o.yukleme_sayisi(en_eski), 2, "ikinci kez yuklenmis olmali")
        dogru(en_eski not in G.budanan_oku(G.get_plan("p1")), "kayittan dusmeli")
        with open(o.oku_cfg()["log_file"]) as f:
            dogru("yeniden yuklenecek" in f.read(), "yeniden yukleme gunluge yazilmali")
    finally: o.temizle()

@test("onizleme budanan kararini formdaki hedefe ve guvenli ada gore verir", "budanan")
def t_budanan_onizleme_hedef():
    o = Ortam()
    try:
        o.plan(keep_days=1, keep_count=0)
        G = o.modul()
        ad = "vzdump-qemu-100-2026_10_10-21_00_00.vma.zst"; o.dosya(ad)
        G.budanan_ekle(G.get_plan("p1"), [ad])
        c = o.oku_cfg(); c["browse_roots"] = [o.dizin]; o.yaz_cfg(c)
        ist = o.sunucu()
        taban = "/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump) + "&plan=p1"
        durum = lambda ek: {x["ad"]: x["durum"] for x in json.load(ist.istek(taban + ek))["dosyalar"]}[ad]
        esit(durum(""), "budandi", "kayitli hedefte budandi")
        esit(durum("&remote=" + urllib.parse.quote("gdrive:baska")), "yuklenir",
             "baska hedefte (formda degistirilmis) kayit gecerli degil")
        esit(durum("&kc=5"), "yuklenir", "formda saklama gevsetilince budandi denmemeli")
    finally: o.temizle()

@test("kota: basarisiz kayitta bekleyen cagri da tekrar kisitina uyar; bayat taze sayilmaz", "kota")
def t_kota_bekle_kisit():
    o = Ortam(quota_retry_sec=60, quota_cache_min=15)
    try:
        G = o.modul()
        cagri = []
        o.yamala(G, "remote_quota", lambda n, t=None: (cagri.append(n), {"ok": False, "error": "x"})[1])
        G._kota_onbellek_yaz("h", {"ok": False, "error": "x"})
        G.remote_quota_onbellekli("h", bekle=True); G.remote_quota_onbellekli("h", bekle=True)
        esit(len(cagri), 0, "kisit icinde bekle=True rclone'u tekrar cagirmamali (45 sn bekletir)")
        # Bayat: ok=True ama TAZE degil -> kisit dolunca arka planda tazelenir
        G._kota_onbellek_yaz("b", {"ok": True, "used": 1, "total": 2})
        G._kota_onbellek_yaz("b", {"ok": False, "error": "zaman asimi (5 sn)"})
        dogru(G._KOTA_ONBELLEK["b"]["veri"].get("bayat"), "on kosul: bayat")
        G._KOTA_ONBELLEK["b"]["son_deneme"] -= 120
        basladi = []
        o.yamala(G.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda s: basladi.append(1)})())
        G.remote_quota_onbellekli("b")
        dogru(basladi, "bayat kayit TTL icinde olsa da tekrar denenmeli")
    finally: o.temizle()

@test("hesap testi tanimsiz adi onbellege yazmaz", "kota")
def t_kota_test_tanimsiz():
    o = Ortam()
    try:
        ist = o.sunucu()
        j = json.load(ist.istek("/api/remote/test?name=yokboyle", yontem="POST", govde="{}"))
        dogru(j["ok"] is False, f"tanimsiz hesap basarisiz donmeli: {j}")
        dogru("yokboyle" not in ist.G._KOTA_ONBELLEK, "tanimsiz ad onbellege girmemeli")
    finally: o.temizle()

@test("normalize edilmemis plan (metin deger) kopyayi dusurmez; buyuk bekleme korunur", "budanan")
def t_ham_plan_degerleri():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan(vzdump_wait_min=2000)
        G = o.modul()
        esit(G.get_plan("p1")["vzdump_wait_min"], 2000.0, "elle yazilmis buyuk deger kirpilmamali")
        esit(G.yas_kurallari({"min_age_min": "10", "max_age_days": "2"}),
             ["--min-age", "10m", "--max-age", "2880m"], "metin degerler")
        ok, n = G.do_copy(dict(G.get_plan("p1"), max_age_days="2"))   # :g ile patlamamali
        dogru(ok, "metin max_age_days ile kopya basarili olmali")
    finally: o.temizle()

@test("yas siniri normalize edilir, varsayilan kapali", "budanan")
def t_yas_siniri_normalize():
    o = Ortam()
    try:
        G = o.modul()
        esit(G.PLAN_DEFAULTS["max_age_days"], 0, "varsayilan 0 (hepsi) olmali -- guvenli taraf")
        for gir, cik in ((None, 0.0), ("", 0.0), ("abc", 0.0), (-3, 0.0), ("1.5", 1.5),
                         (2, 2.0), (99999, 3650.0)):
            o.plan(max_age_days=gir)
            esit(G.get_plan("p1", ) and G.cfg(force=True) and G.get_plan("p1")["max_age_days"],
                 cik, f"giris {gir!r}")
    finally: o.temizle()

@test("yas siniri arayuzde: alan, hizli secim, rozetler, aralik uyarisi", "arayuz")
def t_yas_siniri_arayuz():
    o = Ortam()
    try:
        G = o.modul()
        dogru('id="e-mxage"' in G.HTML, "yas siniri alani gomulu olmali")
        dogru(re.search(r'anahtar: "max_age_days", tip: "sayi"', G.HTML),
              "alan tablosunda sayi tipiyle olmali")
        dogru("mxage=" in G.HTML, "onizleme sorgusu yas sinirini gondermeli")
        for f in ("function yasSec", "function yasUyariCiz"):
            dogru(f in G.HTML, f"{f} gomulu olmali")
        dogru('x.durum === "eski"' in G.HTML and 'x.durum === "budandi"' in G.HTML,
              "yeni durumlarin rozeti olmali")
        dogru("hiç yüklenmez" in G.HTML, "calisma araligi uyarisi metni gomulu olmali")
        # Duzenleyici her girdinin onchange'ini markDirty ile EZIYOR; HTML ozniteligi
        # olarak yazilan yenileme hic calismiyordu. Yenileme acik atamayla baglanmali.
        dogru(re.search(r'fld\("e-inc"\)\.onchange\s*=', G.HTML), "e-inc onizlemeyi yenilemeli")
        dogru(re.search(r'fld\("e-mxage"\)\.onchange\s*=', G.HTML), "e-mxage onizlemeyi yenilemeli")
        # Sinifin kendisi: dongu var olan isleyiciyi zincirlemeli (e-bwauto -> bwAutoToggle)
        dogru(re.search(r"if \(ch\)\s*ch\.call\(e, ev\)", G.HTML),
              "markDirty dongusu HTML'deki onchange'i ezmemeli, zincirlemeli")
        # Zincir her acilista buyumemeli: ozgun isleyici bir kez saklanir
        dogru(re.search(r"if \(!ozgunIsleyici\.has\(e\)\)\s*ozgunIsleyici\.set\(e,", G.HTML),
              "ozgun isleyici yalnizca ilk acilista saklanmali (zincir buyumesin)")
    finally: o.temizle()

@test("kota: kalici hata bayat sayilmaz, test ucu taze sonucu soyler", "kota")
def t_kota_kalici_hata():
    """Kod incelemesi 2026-10-15: bayat yedegi HER hatada devreye giriyordu.
    Iptal edilmis jeton gunlerce 'olcum gecikti' der, hesap testi ise eski
    degerle 'basarili' donerdi."""
    o = Ortam()
    try:
        G = o.modul()
        iyi = {"ok": True, "used": 10, "total": 100}
        G._kota_onbellek_yaz("h", iyi)
        q = G._kota_onbellek_yaz("h", {"ok": False, "error": "Google hiz siniri (paylasilan rclone kimligi) - tekrar denenecek"})
        dogru(q.get("ok") and q.get("bayat"), f"hiz siniri bayat olmali: {q}")
        q = G._kota_onbellek_yaz("h", {"ok": False, "error": "zaman asimi (45 sn) - Google hiz siniri olabilir"})
        dogru(q.get("ok") and q.get("bayat"), "zaman asimi bayat olmali")
        q = G._kota_onbellek_yaz("h", {"ok": False, "error": "couldn't fetch token: invalid_grant"})
        dogru(q.get("ok") is False, f"kalici hata kirmizi kart olmali, bayat degil: {q}")
        # Test ucu: onbellekte saglam deger varken rclone hata verirse ok:false
        c = o.oku_cfg(); o.yaz_cfg(c)
        ist = o.sunucu()
        ist.G._kota_onbellek_yaz("gdrive", dict(iyi))
        os.environ["MOCK_FAIL"] = "about"
        try:
            j = json.load(ist.istek("/api/remote/test?name=gdrive", yontem="POST", govde="{}"))
        finally: os.environ.pop("MOCK_FAIL", None)
        dogru(j["ok"] is False, f"bozuk hesap testi basarili gorunmemeli: {j}")
    finally: o.temizle()

@test("kota: saglikli kaydin suresi dolunca tekrar kisiti uygulanmaz", "kota")
def t_kota_tekrar_yalniz_hatada():
    o = Ortam(quota_cache_min=1, quota_retry_sec=3600)
    try:
        G = o.modul()
        G._kota_onbellek_yaz("h", {"ok": True, "used": 1, "total": 2})
        G._KOTA_ONBELLEK["h"]["zaman"] -= 120; G._KOTA_ONBELLEK["h"]["son_deneme"] -= 120
        basladi = []
        o.yamala(G.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda s: basladi.append(1)})())
        G.remote_quota_onbellekli("h")
        dogru(basladi, "suresi dolan SAGLIKLI kayit arka planda tazelenmeliydi")
    finally: o.temizle()

@test("kota ayarlari sunucuda arayuzle ayni sinirlara kirpilir", "kota")
def t_kota_ayar_sinirlari():
    o = Ortam()
    try:
        G = o.modul()
        G.save_settings({"quota_timeout_sec": 1, "quota_wait_timeout_sec": 100000,
                         "quota_retry_sec": 0, "quota_cache_min": 99999})
        c = G.cfg(force=True)
        esit((c["quota_timeout_sec"], c["quota_wait_timeout_sec"], c["quota_retry_sec"],
              c["quota_cache_min"]), (5, 600, 5, 1440), "sinirlar")
    finally: o.temizle()

@test("kota karti: bayat olsa da doluluk alarmi kalir", "kota")
def t_kota_bayat_dolu():
    o = Ortam()
    try:
        G = o.modul()
        dogru(re.search(r'\(q\.bayat \? " bayat" : ""\)\s*\+ \(pct >= 90', G.HTML),
              "bayat sinifi doluluk sinifini EZMEMELI, eklenmeli")
        dogru(".hesap.bayat.dolu .mini i{background:#f85149}" in G.HTML,
              "bayat+dolu kirmizi kalmali (CSS sirasi grisi kazandirmasin)")
    finally: o.temizle()

@test("'-' ile baslayan hesap/hedef adi rclone'a HIC gitmez (bayrak enjeksiyonu)", "guvenlik")
def t_hesap_adi_bayrak():
    """Guvenlik incelemesi 2026-10-15: `rclone about "--log-file=<yol>:"` root olarak
    dosya olusturdu. Ad arguman listesiyle gidiyor (kabuk yok) ama rclone '-' ile
    baslayan konumsal argumani BAYRAK okur. Sinif: adi rclone'a giden her giris."""
    o = Ortam()
    try:
        o.plan()
        ist = o.sunucu(); G = ist.G
        cagri = []
        gercek = G.rclone
        def izle(a, *x, **k):
            cagri.append(list(a)); return gercek(a, *x, **k)
        o.yamala(G, "rclone", izle)
        kotu = "--log-file=/tmp/pgd-enj"
        bayrakli = lambda: [c for c in cagri if any(str(a).startswith("--log-file") for a in c)]
        dogru(not G.remote_quota(kotu).get("ok"), "remote_quota reddetmeli")
        dogru(not G.remote_delete(kotu).get("ok"), "remote_delete reddetmeli")
        r = G.remote_create("-x", "{}", "drive")
        dogru(not any(c[:3] == ["config", "create", "-x"] for c in cagri), f"bastaki '-' atilmali: {cagri[-3:]}")
        for hedef, yedek in ((kotu + ":k", []), ("gdrive:k", [kotu + ":k"])):
            j = G.save_plan({"name": "x", "remote": hedef, "yedek_hedefler": yedek, "src_dir": o.dump})
            dogru(not j.get("ok"), f"save_plan kabul etmemeli: {hedef} {yedek} -> {j}")
        j = json.load(ist.istek("/api/analiz?src=" + urllib.parse.quote(o.dump)
                                + "&hesap=" + urllib.parse.quote(kotu)))
        dogru(not j["kota"].get("ok") and kotu not in G._KOTA_ONBELLEK, f"analiz: {j['kota']}")
        j = json.load(ist.istek("/api/analiz?src=" + urllib.parse.quote(o.dump) + "&hesap=yokboyle"))
        dogru("yokboyle" not in G._KOTA_ONBELLEK, "tanimsiz hesap onbellege girmemeli")
        esit(bayrakli(), [], "rclone'a '-' ile baslayan ad GITMEMELI")
        # Gecerli adlar hala calisir
        dogru(G.hedef_gecerli("gdrive:proxmox-yedek") and G.hesap_adi_gecerli("samet_drive.2"),
              "gecerli adlar reddedilmemeli")
        # kd/kc sonsuz -> 500 degil
        for v in ("1e309", "inf", "nan", "-5", "abc"):
            r = ist.istek("/api/kaynak-dosyalar?src=" + urllib.parse.quote(o.dump)
                          + "&plan=p1&kd=" + v + "&kc=" + v)
            esit(r.status, 200, f"kd/kc={v}")
    finally: o.temizle()

@test("form alanlari tipine uygun kontrolle ciziliyor", "arayuz")
def t_alan_tipleri():
    """Dogrulama tablodan turuyordu ama girdinin KENDISI duz metin kutusuydu:
    saat alaninda telefonda saat secici cikmiyor, sayi alaninda artir/azalt
    calismiyordu. Tip artik tek kaynaktan (alan tablosu) uygulanir."""
    o = Ortam()
    try:
        G = o.modul()
        # 1) Saat alanlari HTML'de dogrudan saat secici olmali (JS'ten once de dogru)
        for aid in ("e-runat", "e-rat"):
            dogru(re.search(r'<input[^>]*type="time"[^>]*id="' + aid + '"', G.HTML),
                  f"{aid} type=time olmali")
        # 2) Tipleri tablodan uygulayan islev gomulu ve baslangicta cagriliyor
        dogru("function alanTipleriniUygula" in G.HTML, "tip uygulayici gomulu olmali")
        dogru(re.search(r"alanTipleriniUygula\(\);", G.HTML), "baslangicta cagrilmali")
        # 3) Tabloda min/max tasiyan her sayi alani icin HTML'de number girdisi var
        tablo = re.findall(r'\{\s*id:\s*"(e-[^"]+)"[^}]*?tip:\s*"sayi"', G.HTML)
        dogru(len(tablo) >= 10, f"sayi alani sayisi beklenenden az: {len(tablo)}")
        for aid in tablo:
            m = re.search(r'<(input|select)[^>]*id="' + aid + '"', G.HTML)
            if not m: continue           # select ile gelenler kendi kontrolunu tasir
            if m.group(1) == "select": continue
            dogru(re.search(r'<input[^>]*type="number"[^>]*id="' + aid + '"', G.HTML)
                  or re.search(r'<input[^>]*id="' + aid + '"[^>]*type="number"', G.HTML),
                  f"{aid} number girdisi olmali")
        # 4) Hicbir dosyanin eslesmedigi filtre SESSIZ kalmamali (kural 5)
        dogru("hiçbir dosya eşleşmedi" in G.HTML, "bos filtre uyarisi gomulu olmali")
        dogru("saklama süresi dolunca silinir" in G.HTML,
              "uyari, eskilerin erimesi riskini de soylemeli")
        # 5) Dahil etme filtresi alani ve canli onizleme baglantisi
        dogru('id="e-inc"' in G.HTML, "dahil etme filtresi alani olmali")
        dogru("&inc=" in G.HTML, "filtre listeleme sorgusuna eklenmeli")
    finally: o.temizle()

@test("misafir secici: klasordeki misafirler ve secim durumu olculur", "kaynak")
def t_misafir_ozeti():
    """Kullanici 'sadece 100 nolu misafiri yedekle' diyebilmeli. Bunun icin
    once klasorde HANGI misafirlerin oldugunu urun sayacak; secim durumu da
    tahminden degil, dosyalarin desene fiilen uymasindan turemeli."""
    o = Ortam()
    try:
        G = o.modul()
        for gun in ("08", "09"):
            for uz in (".tar.zst", ".tar.zst.notes", ".log"):
                o.dosya(f"vzdump-lxc-100-2026_08_{gun}-21_00_00{uz}", 1024, yas_sn=7200)
            o.dosya(f"vzdump-qemu-105-2026_08_{gun}-22_00_00.vma.zst", 4096, yas_sn=7200)
        o.dosya("notlar.txt", 64, yas_sn=7200)

        # 1) Filtre KAPALI: hepsi secili, cunku klasordeki her sey yuklenir
        p0 = o.plan(skip_patterns=["*.dat"], min_age_min=0, include_patterns=[])
        r0 = G.kaynak_dosyalar(o.dump, p0)
        m0 = {g["ad"]: g for g in r0["misafirler"]}
        dogru(set(m0) == {"lxc-100", "qemu-105"}, f"iki misafir bulunmali: {sorted(m0)}")
        dogru(all(g["secili"] for g in m0.values()), "filtre kapaliyken hepsi secili olmali")
        dogru(m0["lxc-100"]["set"] == 2, f"lxc-100 iki set olmali: {m0['lxc-100']['set']}")
        dogru(m0["lxc-100"]["dosya"] == 6, f"lxc-100 alti dosya olmali: {m0['lxc-100']['dosya']}")
        dogru(m0["qemu-105"]["set"] == 2, f"qemu-105 iki set olmali: {m0['qemu-105']['set']}")
        # Misafir olmayan dosya listeye girmemeli, ama dosya listesinde durmali
        dogru(any(x["ad"] == "notlar.txt" for x in r0["dosyalar"]), "notlar.txt listede olmali")

        # 2) Seciciyle uretilen desen: yalnizca o misafir secili kalir
        desen = G.misafir_deseni("lxc", "100")
        dogru(desen == "vzdump-lxc-100-*", f"uretilen desen yanlis: {desen}")
        p1 = o.plan(skip_patterns=["*.dat"], min_age_min=0, include_patterns=[desen])
        r1 = G.kaynak_dosyalar(o.dump, p1)
        m1 = {g["ad"]: g for g in r1["misafirler"]}
        dogru(m1["lxc-100"]["secili"] and not m1["qemu-105"]["secili"],
              f"yalnizca lxc-100 secili olmali: {[(g['ad'], g['secili']) for g in r1['misafirler']]}")
        dogru(m1["lxc-100"]["yuklenir"] == 6, f"lxc-100'un 6 dosyasi yuklenmeli: {m1['lxc-100']['yuklenir']}")
        dogru(m1["qemu-105"]["yuklenir"] == 0, "secili olmayan misafirden dosya yuklenmemeli")
        dogru(r1["yuklenecek"] == 6, f"toplam 6 dosya yuklenmeli: {r1['yuklenecek']}")

        # 3) Arsiv, notes ve log AYNI sete girer -- yani hepsi saklamaya dahildir.
        #    (Olculdu 2026-08-09: dump_regex bastan eslesiyor, .log ve .notes de
        #     kalibin icinde. "Yuklenir ama hic silinmez" durumu olusmuyor.)
        dogru(r1["saklama_disi"] == 0, f"saklama disi dosya olmamali: {r1['saklama_disi']}")
        setler = G.collect_sets([{"Name": x["ad"], "Size": x["boyut"], "ModTime": "",
                                  "IsDir": False} for x in r1["dosyalar"]
                                 if x["durum"] == "yuklenir"])
        kapsanan = sum(len(v["files"]) for v in setler.values())
        dogru(len(setler) == 2 and kapsanan == 6,
              f"6 dosya 2 sete girmeli, {kapsanan} dosya {len(setler)} sette")
    finally: o.temizle()

@test("misafir deseni alt dize tuzagini kapatir (1001/2100)", "kaynak")
def t_misafir_deseni_alt_dize():
    """SINIF TESTI. '*100*' sezgisel ama yanlis: alt dize eslesmesi oldugu icin
    lxc-1001 ve qemu-2100 gibi BASKA misafirleri de kapar. Bugun klasorde oyle
    biri olmayabilir; desen ise plana yazilir ve yarin eklenen misafirde sessizce
    devreye girer -- kullanici yalnizca 100'u yedekledigini sanarak.

    Urunun urettigi kalip alan hedeflidir; ikisi burada karsilastirilir."""
    o = Ortam()
    try:
        G = o.modul()
        hedef = "vzdump-lxc-100-2026_08_09-21_00_00.tar.zst"
        tuzak = ["vzdump-lxc-1001-2026_08_09-21_00_00.tar.zst",
                 "vzdump-qemu-2100-2026_08_09-22_00_00.vma.zst"]
        for a in [hedef] + tuzak: o.dosya(a, 1024, yas_sn=7200)

        # 1) Tuzak gercek mi? Once elle yazilan desenle olculur.
        p_alt = o.plan(skip_patterns=[], min_age_min=0, include_patterns=["*100*"])
        r_alt = G.kaynak_dosyalar(o.dump, p_alt)
        yuk_alt = {x["ad"] for x in r_alt["dosyalar"] if x["durum"] == "yuklenir"}
        dogru(yuk_alt == {hedef, *tuzak},
              f"tuzak dogrulanamadi, *100* uc dosyayi da almaliydi: {sorted(yuk_alt)}")

        # 2) Urunun uretttigi desen yalnizca hedefi alir
        p_iyi = o.plan(skip_patterns=[], min_age_min=0,
                       include_patterns=[G.misafir_deseni("lxc", "100")])
        r_iyi = G.kaynak_dosyalar(o.dump, p_iyi)
        yuk_iyi = {x["ad"] for x in r_iyi["dosyalar"] if x["durum"] == "yuklenir"}
        dogru(yuk_iyi == {hedef}, f"yalnizca hedef misafir yuklenmeliydi: {sorted(yuk_iyi)}")
        m = {g["ad"]: g["secili"] for g in r_iyi["misafirler"]}
        dogru(m == {"lxc-100": True, "lxc-1001": False, "qemu-2100": False},
              f"secim durumu yanlis: {m}")

        # 3) Ayni karsilastirma GERCEK rclone ile: arayuzun tahmini ile rclone'un
        #    karari ayni olmali, yoksa ekranda gosterdigimiz sey yalan olur.
        gercek = None
        for aday in ("/opt/homebrew/bin/rclone", "/usr/local/bin/rclone", "/usr/bin/rclone"):
            if os.path.exists(aday): gercek = aday; break
        if not gercek:
            print("      (gercek rclone yok, karsilastirma atlandi)")
            return
        hedef_dizin = os.path.join(o.dizin, "rk")
        for desen, beklenen in ((["*100*"], {hedef, *tuzak}),
                                ([G.misafir_deseni("lxc", "100")], {hedef})):
            shutil.rmtree(hedef_dizin, ignore_errors=True); os.makedirs(hedef_dizin)
            args = [gercek, "copy", o.dump, hedef_dizin, "-q"]
            args += G.filtre_kurallari({"skip_patterns": [], "include_patterns": desen})
            subprocess.run(args, check=True)
            dogru(set(os.listdir(hedef_dizin)) == beklenen,
                  f"rclone {desen}: beklenen {sorted(beklenen)}, gelen {sorted(os.listdir(hedef_dizin))}")
    finally: o.temizle()

@test("kota olculunce arayuze HABER gider", "izleme")
def t_kota_olayi():
    """Kota arka planda olculuyor ('rclone about' 34 sn surebiliyor). Sorun
    olcumde degil, bitisin kimseye soylenmemesindeydi: deger bellekte duruyor,
    state.json degismedigi icin izleyici de bir sey yaymiyor ve acik duran
    arayuz veriyi ancak 60 sn'lik yoklamada goruyordu. Kullanicinin gordugu:
    ilk acilista kota yok, F5'e basinca var.

    Olculdu 2026-08-09: veri 3,2 sn'de hazirdi, 14 sn boyunca TEK olay gitmedi."""
    o = Ortam()
    try:
        G = o.modul()
        no = G.OLAY.abone_ol()          # yayin yalnizca abone varken yapilir
        try:
            G._KOTA_ONBELLEK.clear()
            # Ilk cagri: onbellek bos -> "bekliyor" doner, olcum arka plana gider
            ilk = G.remote_quota_onbellekli("gdrive")
            dogru(ilk.get("bekliyor") is True,
                  f"ilk cagri beklemeye dusmeli, gelen: {ilk}")
            dogru(ilk.get("ok") is None, "olculurken ok=None olmali (hata DEGIL)")
            basla = time.time()
            while G._KOTA_ISLER and time.time() - basla < 10: time.sleep(0.05)
            pk = G.OLAY.bekle(no, 2.0)
            dogru(pk, "kota gelince durum olayi yollanmali (yollanmadi)")
            dogru(pk[0] == "durum", f"olay turu durum olmali: {pk[0]}")
            hes = {h["name"]: h for h in (pk[1].get("hesaplar") or [])}
            dogru("gdrive" in hes, f"olay hesaplari tasimali: {list(hes)}")
            dogru(hes["gdrive"]["quota"].get("ok") is True,
                  f"olaydaki kota hazir olmali: {hes['gdrive']['quota']}")
            # Ikinci cagri artik onbellekten aninda gelir
            ikinci = G.remote_quota_onbellekli("gdrive")
            dogru(ikinci.get("ok") is True and not ikinci.get("bekliyor"),
                  f"onbellekten hazir gelmeliydi: {ikinci}")
        finally: G.OLAY.ayril(no)
    finally: o.temizle()

@test("kota olculurken 'okunamadi' HATASI gosterilmez", "arayuz")
def t_kota_bekliyor_ekrani():
    """Ilk acilista her hesap icin kirmizi '⚠ kota okunamadi' karti ciziliyordu;
    oysa ortada ariza yok, olcum suruyordu. Gecici durum ile gercek hata ayni
    ekranda gosterilirse kullanici var olmayan bir sorunu kovalar."""
    o = Ortam()
    try:
        G = o.modul()
        dogru("kota ölçülüyor" in G.HTML, "bekleme metni gomulu olmali")
        # Bekleme dali, hata dalindan ONCE gelmeli; yoksa !q.ok once yakalar.
        # Sira, islevin KENDI govdesinde aranir: "kota okunamadi" dizesi ceviri
        # tablosunda da geciyor ve tum dosyada arayan bir denetim yanilir
        # (once boyle yazildi ve yanlis yerde kirmizi verdi).
        bas = G.HTML.find("function hesapSerit")
        dogru(bas > 0, "hesapSerit islevi gomulu olmali")
        govde = G.HTML[bas:bas + 2500]
        i_bek = govde.find("q.bekliyor")
        i_hata = govde.find("kota okunamadı")
        dogru(0 < i_bek < i_hata,
              f"bekleme dali hata dalindan once olmali (bekliyor={i_bek}, hata={i_hata})")
        # Akis kapaliysa da kendiliginden tazelensin
        dogru("kotaTimer" in G.HTML, "bekleyen kota icin kisa araliktaki tazeleme olmali")
    finally: o.temizle()

@test("gecici kota hatasi eldeki DOGRU degeri silmez", "izleme")
def t_kota_bayat_korunur():
    """Ekranda 'sametdrive - hata / zaman asimi' karti cikti. Ariza yoktu:
    Google, rclone'un ortak OAuth projesini hiz sinirina takmisti (403
    rateLimitExceeded), rclone ustel geri cekilmeyle tekrar denedi ve tek bir
    sorgu 50 sn surdu. Olculdu 2026-08-10 (uretim host): ayni komut 11 kez
    ~1 sn, 1 kez 50.1 sn.

    Asil kusur oradaki gecikme degil, BASARISIZ olcumun onbellekteki dogru
    degeri silmesiydi: 10 dakikalik saglam kota hata ile ezildi."""
    o = Ortam()
    try:
        G = o.modul()
        G._KOTA_ONBELLEK.clear()
        iyi = G.remote_quota_onbellekli("gdrive", bekle=True)
        dogru(iyi.get("ok") is True, f"once saglam olcum olmali: {iyi}")
        toplam, kullanilan = iyi.get("total"), iyi.get("used")
        dogru(toplam, "sahte rclone kota dondurmeli")

        # Simdi YALNIZCA kota sorgusu zaman asimina ugrasin; hesap listesi
        # calismaya devam etsin (hepsini bozarsak olculen sey degisir)
        gercek = G.rclone
        G.rclone = lambda a, timeout=None: ((124, "", "zaman asimi")
                                            if a[:1] == ["about"] else gercek(a, timeout))
        sonra = G.remote_quota_onbellekli("gdrive", zorla=True)
        dogru(sonra.get("ok") is True,
              f"bayat deger hala GECERLI sayilmali (kirmizi hata degil): {sonra}")
        esit(sonra.get("total"), toplam, "toplam kota korunmali")
        esit(sonra.get("used"), kullanilan, "kullanilan kota korunmali")
        dogru(sonra.get("bayat") is True, "bayat isareti konmali")
        dogru("zaman asimi" in (sonra.get("bayat_hata") or ""),
              f"bayatlik sebebi tasinmali: {sonra.get('bayat_hata')}")
        # Ana ekran ozeti de yuzdeyi kaybetmemeli
        oz = {h["name"]: h for h in G.hesap_ozeti()}
        dogru(oz["gdrive"]["pct"] is not None, f"yuzde kaybolmamali: {oz['gdrive']}")

        # Hic saglam deger YOKKEN hata gercekten hata olarak gorunmeli
        G._KOTA_ONBELLEK.clear()
        bos = G.remote_quota_onbellekli("gdrive", bekle=True)
        dogru(bos.get("ok") is False, f"elde deger yoksa hata gizlenmemeli: {bos}")
    finally: o.temizle()

@test("hiz siniri hatasi 'ariza' gibi yazilmaz", "izleme")
def t_kota_hiz_siniri_metni():
    """403 rateLimitExceeded rclone'un paylasilan Google projesinden gelir;
    ham JSON'u kullaniciya basmak hesabi bozuk sandiriyor."""
    o = Ortam()
    try:
        G = o.modul()
        ham = ('googleapi: Error 403: Quota exceeded for quota metric \'Queries\' '
               'and limit \'Queries per minute\' of service \'drive.googleapis.com\' '
               'for consumer \'project_number:202264815644\'., rateLimitExceeded')
        m = G.kota_hata_metni(ham)
        dogru("hiz siniri" in m, f"hiz siniri anlasilir yazilmali: {m}")
        dogru("rateLimitExceeded" not in m, "ham API cikti ekrana basilmamali")
        # Zaman asimi hangi sinirda oldugunu soylesin
        z = G.kota_hata_metni("zaman asimi", 120)
        dogru("120" in z, f"zaman asimi suresi gorunmeli: {z}")
        # Taninmayan hata oldugu gibi kalsin, yutulmasin
        esit(G.kota_hata_metni("boyle bir hesap yok"), "boyle bir hesap yok")
    finally: o.temizle()

@test("kota zaman asimi sabit degil, ayardan gelir", "izleme")
def t_kota_zaman_asimi_parametrik():
    """45 sn sabit kodluydu ve 50 sn suren gercek sorgu yuzunden yaniliyordu.
    Sinir artik ayardan gelir; arka plan ile kullanicinin bekledigi yol ayri."""
    o = Ortam(quota_timeout_sec=137, quota_wait_timeout_sec=11, quota_retry_sec=1)
    try:
        G = o.modul()
        gorulen = []
        G.rclone = lambda a, timeout=None: (gorulen.append(timeout), (0, "{}", ""))[1]
        G.remote_quota("gdrive")
        esit(gorulen[-1], 137.0, "arka plan zaman asimi ayardan gelmeli")
        G._KOTA_ONBELLEK.clear()
        G.remote_quota_onbellekli("gdrive", bekle=True)
        esit(gorulen[-1], 11.0, "kullanicinin bekledigi sorgu kisa sinirda olmali")
        esit(G.kota_bekleme_tmo(), 11.0, "bekleme siniri ayardan okunmali")
        import inspect
        kaynak = inspect.getsource(G.remote_quota)
        dogru("quota_timeout_sec" in kaynak, "sinir config'ten okunmali, sabit olmamali")
    finally: o.temizle()

@test("basarisiz kota sorgusu saniyede bir tekrarlanmaz", "izleme")
def t_kota_tekrar_kisiti():
    """Arayuz olculmeyi bekleyen hesap gorunce 3 sn'de bir yokluyor. Basarisiz
    sorgu her yoklamada yeniden denenirse rclone dakikada 20 kez calisir ve
    hiz sinirinin suresini uzatir."""
    o = Ortam(quota_retry_sec=300)
    try:
        G = o.modul()
        G._KOTA_ONBELLEK.clear()
        sayac = []
        gercek = G.rclone
        G.rclone = lambda a, timeout=None: ((sayac.append(1), (124, "", "zaman asimi"))[1]
                                            if a[:1] == ["about"] else gercek(a, timeout))
        G.remote_quota_onbellekli("gdrive", bekle=True)
        esit(len(sayac), 1, "ilk sorgu calismali")
        for _ in range(5):
            G.remote_quota_onbellekli("gdrive")
        basla = time.time()
        while G._KOTA_ISLER and time.time() - basla < 3: time.sleep(0.05)
        esit(len(sayac), 1, f"tekrar kisiti icinde yeniden denenmemeli ({len(sayac)} cagri)")
        # Kisit dolunca yeniden denenir
        G._KOTA_ONBELLEK["gdrive"]["son_deneme"] = 0
        G.remote_quota_onbellekli("gdrive")
        basla = time.time()
        while G._KOTA_ISLER and time.time() - basla < 3: time.sleep(0.05)
        esit(len(sayac), 2, "kisit dolunca yeniden denenmeli")
    finally: o.temizle()

@test("bayat kota kirmizi 'hata' karti olarak cizilmez", "arayuz")
def t_kota_bayat_ekrani():
    """Gecici gecikme ile gercek ariza ayni kirmizi kartta gosterilirse
    kullanici var olmayan bir sorunu kovalar (ayni sinif: bkz. bekleme dali)."""
    o = Ortam()
    try:
        G = o.modul()
        bas = G.HTML.find("function hesapSerit")
        dogru(bas > 0, "hesapSerit gomulu olmali")
        govde = G.HTML[bas:bas + 3000]
        dogru("bayat" in govde, "bayat dali arayuzde olmali")
        i_hata = govde.find('"hesap hata"')
        i_bayat = govde.find("q.bayat")
        dogru(0 < i_hata < i_bayat,
              f"bayat dali !q.ok dalindan SONRA gelmeli (hata={i_hata}, bayat={i_bayat})")
        dogru("ölçüm gecikti" in G.HTML, "gecikme metni gomulu olmali")
    finally: o.temizle()


@test("gomulu arayuz paketi bastan sona kosuyor", "arayuz")
def t_paket_acilisi():
    """SINIF TESTI -- 1.9.0'da arayuz SESSIZCE oldu ve canliya oyle gitti.

    tsc tek dosyaya birlestiriyor (outFile). app.ts'in sonundaki acilis satiri
    alanTipleriniUygula() cagiriyordu; o islev alanlar.ts'teki PLAN_ALANLARI
    tablosunu okuyor ve alanlar.ts app.ts'ten SONRA birlestiriliyor. Sonuc:
    const TDZ'de yakalandi, paket o satirda oldu, plan listesi hic cizilmedi.
    Sayfa yine HTTP 200 donuyordu ve icinde tum metinler vardi -- yani
    "dosyada su dize var mi" turu her dogrulama GECIYORDU.

    Bu yuzden bu test dizeye degil, tarayicida FIILEN kosan pakete bakar:
    paketin en sonunda tanimlanan tablo erisilebiliyor mu?"""
    chrome = None
    for aday in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium",
                 "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if os.path.exists(aday): chrome = aday; break
    if not chrome:
        raise AssertionError("ATLA: Chrome yok, paket acilisi tarayicida sinanamadi")
    o = Ortam()
    try:
        G = o.modul()
        # Hata toplayici paketten ONCE, prob paketten SONRA calisir.
        toplayici = ("<script>window.__h=[];addEventListener('error',"
                     "function(e){window.__h.push(String(e.message))});</script>")
        prob = ("<script>(function(){var d='TABLO-YOK';try{"
                "d=(typeof PLAN_ALANLARI!=='undefined'&&PLAN_ALANLARI.length>0)"
                "?'ACILDI':'TABLO-YOK';}catch(e){d='TDZ:'+e.message;}"
                "document.title='PROBE|'+d+'|'+(window.__h||[]).join(';');})();</script>")
        html = G.HTML.replace("<script>", toplayici + "<script>", 1)
        dogru(toplayici in html, "hata toplayici yerlestirilemedi")
        html = html.replace("</body>", prob + "</body>")
        yol = os.path.join(o.dizin, "paket.html")
        with open(yol, "w", encoding="utf-8") as f: f.write(html)
        r = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                            "--virtual-time-budget=8000", "--dump-dom", "file://" + yol],
                           capture_output=True, text=True, timeout=120)
        m = re.search(r"PROBE\|([^|<]*)\|([^<]*)", r.stdout)
        dogru(m, f"prob sonucu okunamadi (chrome cikti {r.returncode})")
        durum, hatalar = m.group(1).strip(), m.group(2).strip()
        dogru(durum == "ACILDI",
              f"paket bastan sona kosmadi: {durum} / tarayici hatalari: {hatalar or '(yok)'}")
        dogru("before initialization" not in hatalar,
              f"acilista TDZ hatasi var: {hatalar}")
        # Acilis paket bittikten sonraya ertelenmis olmali (sira degisirse de yasasin)
        dogru('addEventListener("DOMContentLoaded", baslat)' in G.HTML
              or "addEventListener('DOMContentLoaded', baslat)" in G.HTML,
              "acilis DOMContentLoaded'a ertelenmis olmali")
    finally: o.temizle()

@test("misafir secici arayuze gomulu ve desen kutusuna bagli", "arayuz")
def t_misafir_secici_arayuz():
    """Secici deseni URETIR, desen kutusu sozlesme olarak gorunur kalir.
    Kutucuk isaretlemek plana ne yazildigini gizlerse kullanici neyi
    yedekledigini okuyamaz."""
    o = Ortam()
    try:
        G = o.modul()
        dogru('id="e-misafir"' in G.HTML, "misafir secici kabi gomulu olmali")
        dogru('id="e-inc"' in G.HTML, "desen kutusu gorunur kalmali")
        for f in ("function misafirSec", "function misafirCiz", "function incUyariCiz",
                  "function incDuzelt", "function incJetonlar"):
            dogru(f in G.HTML, f"{f} gomulu olmali")
        # Secici listeyi cizen yol gercekten cagriliyor mu
        dogru(re.search(r"misafirCiz\(j\.misafirler", G.HTML), "liste yuklenince secici cizilmeli")
        dogru(re.search(r"incUyariCiz\(\);", G.HTML), "alt dize uyarisi da cizilmeli")
        # Filtre KAPALI ile "hepsi isaretli" ayni sey degil; fark yazili olmali
        dogru("ileride eklenecek misafirler dahil" in G.HTML,
              "bos filtrenin ileriki misafirleri de kapsadigi soylenmeli")
        dogru("kendiliğinden dahil olmaz" in G.HTML,
              "acik filtrede yeni misafirin dahil OLMADIGI soylenmeli")
        # Desen sessizce degistirilmemeli: yeniden yazildiginda kullaniciya denir
        dogru("yeniden yazıldı" in G.HTML, "desen yeniden yazilinca haber verilmeli")
        # Alt dize uyarisi ve tek tikla duzeltme
        dogru("alt dize eşleşmesi" in G.HTML, "alt dize uyarisi gomulu olmali")
        dogru(re.search(r'onclick="incDuzelt\(', G.HTML), "duzelt dugmesi bagli olmali")
    finally: o.temizle()

@test("DURDURULAN KOSUDA HICBIR YEDEK SILINMEZ", "durdur")
def t_durdur_silmez():
    """Projenin en onemli kurali, durdurma yolundan gecen hali.

    Kullanici 'dur' dedi diye eskiler silinemez: yukleme tanim geregi yarim
    kaldi. prune_on_failure ACIK olsa bile silme yapilmamali -- normalde o bayrak
    'basarisiz olsa da sil' demek, ama durdurmayi kullanici istedi ve bu
    'eskileri sil' anlamina gelmez."""
    o = Ortam()
    try:
        G = o.modul()
        p = o.plan(prune_on_failure=True)     # en tehlikeli ayar acik
        G.load_cfg()
        silinenler = []
        o.yamala(G, "do_prune", lambda *a, **k: silinenler.append("prune") or 0)
        o.yamala(G, "do_purge_trash", lambda *a, **k: silinenler.append("purge") or 0)
        o.yamala(G, "hostconf_prune", lambda *a, **k: silinenler.append("hostconf") or 0)
        o.yamala(G, "lsjson_ok", lambda *a, **k: (True, []))

        moved, purged, atlandi = G._asama_retention(p, "p1", ok=False, durduruldu=True)
        dogru(atlandi, "durdurulan kosuda retention atlanmali")
        dogru(moved == 0 and purged == 0, f"hicbir sey silinmemeli: {moved}/{purged}")
        dogru(not silinenler, f"silme fonksiyonu HIC cagrilmamali, cagrilan: {silinenler}")

        # Karsilastirma: durdurma yokken ayni ayar SILER (test gercekten olcuyor mu?)
        silinenler.clear()
        G._asama_retention(p, "p1", ok=False, durduruldu=False)
        dogru(silinenler, "kontrol: durdurma olmadan prune_on_failure ile silme beklenir")
    finally: o.temizle()

@test("durdurma istegi rclone'u sonlandirir", "durdur")
def t_durdur_rclone():
    """Bayrak konunca gercekten sonlaniyor mu, yoksa kosu sonuna kadar mi
    devam ediyor? Uzun surecek gercek bir alt surec baslatilip olculur."""
    o = Ortam()
    try:
        G = o.modul()
        c = o.oku_cfg(); c["durdur_kontrol_sn"] = 0.5; o.yaz_cfg(c); G.cfg(force=True)
        G.durdur_temizle("p1")
        # rclone yerine uzun uyuyan gercek bir alt surec. Yamadan ONCE yakalanir,
        # yoksa yama kendini cagirir.
        gercek_popen = G.subprocess.Popen
        o.yamala(G.subprocess, "Popen", lambda a, **k: gercek_popen(
            [sys.executable, "-c", "import time;time.sleep(30)"], **k))
        def gecikmeli_dur():
            time.sleep(1.0); G.durdur_iste("p1")
        import threading as _t
        _t.Thread(target=gecikmeli_dur, daemon=True).start()
        t0 = time.time()
        rc, tail = G.rclone_stream(["copy", "a", "b"],
                                   iptal=lambda: G.durdur_isteniyor("p1"))
        gecen = time.time() - t0
        dogru(gecen < 15, f"durdurma 15 sn icinde gerceklesmeli, {gecen:.1f} sn surdu")
        dogru(any("kullanici istegiyle durduruldu" in x for x in tail),
              f"cikti durdurmayi belirtmeli: {tail[-3:]}")
        dogru(rc != 0, f"durdurulan kosu basarili donmemeli (rc={rc})")
    finally:
        G.durdur_temizle("p1"); o.temizle()

@test("durdurma ucu ve durum akisi", "durdur")
def t_durdur_ucu():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)       # bos kaynak artik HATA sayiliyor
        G = o.modul(); o.plan(); G.load_cfg()
        G.durdur_temizle("p1")
        # Calismayan planda durdurma reddedilmeli
        r = G.run_action("stop", "p1")
        dogru(not r["ok"] and "calismiyor" in r["msg"], f"calismayan plan: {r}")
        dogru(not G.durdur_isteniyor("p1"), "reddedilen istek bayrak birakmamali")

        # Kilit tutulurken (yani kosu surerken) durdurma kabul edilmeli
        kilit = open(G.lock_path("p1"), "a+")
        fcntl.flock(kilit, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = G.run_action("stop", "p1")
        dogru(r["ok"], f"calisan planda durdurma kabul edilmeli: {r}")
        dogru(G.durdur_isteniyor("p1"), "bayrak konmali")
        r2 = G.run_action("stop", "p1")
        dogru(r2["ok"] and "zaten" in r2["msg"], f"ikinci istek anlamli donmeli: {r2}")
        fcntl.flock(kilit, fcntl.LOCK_UN); kilit.close()

        # Bayrak yeni kosuyu dogar dogmaz oldurmemeli: do_run basta temizler
        G.do_run("p1", trigger="manuel")
        st = G.pstate(G.read_state(), "p1")
        dogru(st["status"] == "basarili",
              f"eski bayrak yeni kosuyu etkilememeli, durum: {st['status']}")
        dogru(not G.durdur_isteniyor("p1"), "kosu sonunda bayrak temizlenmeli")
    finally:
        G.durdur_temizle("p1"); o.temizle()

@test("durdurma hata sayilmaz, hata maili gitmez", "durdur")
def t_durdur_bildirim():
    """Kullanicinin kendi bastigi dugme 'HATA' bildirimi uretirse guven kaybolur."""
    o = Ortam()
    try:
        G = o.modul()
        p = o.plan(notify_failure=True, notify_skipped=False, notify_success=False)
        G.load_cfg()
        dogru(not G.notify_wanted(p, "durduruldu"),
              "durdurmada bildirim notify_skipped'e bagli olmali, notify_failure'a degil")
        p2 = dict(p, notify_skipped=True)
        dogru(G.notify_wanted(p2, "durduruldu"),
              "notify_skipped acikken durdurma bildirimi istenebilmeli")
        dogru(G.notify_wanted(p, "HATA"), "kontrol: gercek hata yine bildirilmeli")
    finally: o.temizle()

@test("soguma suresi: basarili kosudan sonra slot atlanir", "soguma")
def t_soguma():
    from datetime import datetime, timedelta
    """Elle yedek alindiktan kisa sure sonra zamanlayici ayni isi tekrarlamasin.
    Onemli ayrinti: slot ERTELENMEZ, ATLANIR -- yoksa yedek gunduz kendiliginden
    baslardi (bu projede tam olarak bu yasandi)."""
    o = Ortam()
    try:
        G = o.modul()
        o.plan(run_at="03:00", cooldown_hours=6)
        G.load_cfg()
        p = G.get_plan("p1")
        gun = datetime.now().replace(hour=3, minute=0, second=0, microsecond=0)

        def durum(bitis, st="basarili"):
            return {"last_run": bitis.strftime(G.TS_FMT), "status": st}

        # 02:10'da basarili bitti -> 03:00 slotu atlanir
        dogru(not G.is_due(p, durum(gun - timedelta(minutes=50)), ref=gun + timedelta(minutes=5)),
              "soguma icindeki basarili kosu slotu tuketmeli")
        # ...ve gun boyu atlanmis kalir, sonradan kendiliginden baslamaz
        for saat in (8, 13, 20):
            dogru(not G.is_due(p, durum(gun - timedelta(minutes=50)),
                               ref=gun.replace(hour=saat)),
                  f"saat {saat}:00'da kendiliginden baslamamali (erteleme degil, atlama)")
        # 7 saat once bitti -> sogumanin disinda, calisir
        dogru(G.is_due(p, durum(gun - timedelta(hours=7)), ref=gun + timedelta(minutes=5)),
              "soguma disindaki kosu slotu tuketmemeli")
        # HATA ile bittiyse sogumaya girmez: aksaklik yedeksiz gun yaratmasin
        dogru(G.is_due(p, durum(gun - timedelta(minutes=50), "HATA"), ref=gun + timedelta(minutes=5)),
              "hatali kosu sonrasi plan saatinde yeniden denenmeli")
        dogru(G.is_due(p, durum(gun - timedelta(minutes=50), "durduruldu"), ref=gun + timedelta(minutes=5)),
              "durdurulan kosu sonrasi plan saatinde yeniden denenmeli")
        # Ertesi gun normal saatinde doner
        dogru(G.is_due(p, durum(gun - timedelta(minutes=50)),
                       ref=gun + timedelta(days=1, minutes=5)),
              "ertesi gun normal calismali")

        # 0 = kapali (eski davranis birebir korunur)
        o.plan(run_at="03:00", cooldown_hours=0); G.load_cfg()
        dogru(G.is_due(G.get_plan("p1"), durum(gun - timedelta(minutes=50)),
                       ref=gun + timedelta(minutes=5)),
              "soguma kapaliyken eski davranis surmeli")
    finally: o.temizle()

@test("soguma suresi parametrik ve sinirli", "soguma")
def t_soguma_parametrik():
    o = Ortam()
    try:
        G = o.modul()
        dogru(G.PLAN_DEFAULTS["cooldown_hours"] == 6, "varsayilan 6 saat olmali")
        for giren, beklenen in ((3, 3.0), ("12", 12.0), (-5, 0.0), (9999, 168.0), ("abc", 6)):
            q = G.norm_plan({"id": "x", "name": "x", "src_dir": "/tmp",
                             "remote": "g:h", "cooldown_hours": giren})
            dogru(q["cooldown_hours"] == beklenen,
                  f"{giren!r} -> {q['cooldown_hours']}, beklenen {beklenen}")
        dogru('id="e-cool"' in G.HTML, "arayuzde alan olmali")
        dogru("cooldown_hours" in G.HTML, "arayuz alani plan anahtarina baglanmali")
    finally: o.temizle()

@test("butunluk referansi arayuzden yenilenebiliyor", "butunluk")
def t_butunluk_arayuz():
    """Uyari kullaniciyi SSH'a yolluyordu: ekranda 'pve-gdrive butunluk
    --sabitle' yaziyor ama arayuzde karsiligi yoktu. Bakim islemleri arayuzde
    durur."""
    o = Ortam()
    try:
        o.plan()
        ist = o.sunucu(); G = ist.G
        # Once referans yok
        d, m = G.butunluk_kontrol()
        # Arayuz ucu referansi alsin
        r = json.load(ist.istek("/api/butunluk/sabitle", yontem="POST"))
        dogru(r["ok"], f"uc basarili donmeli: {r}")
        dogru(len(r.get("sha256", "")) == 64, f"sha256 donmeli: {r}")
        d2, m2 = G.butunluk_kontrol()
        dogru(d2 == "iyi", f"referans alindiktan sonra durum iyi olmali: {d2} / {m2}")
        # Kim yenilemis, durum dosyasina yazilmali
        st = G.read_state()
        dogru("arayuz" in str(st.get("betik_sha_sebep", "")),
              f"sebep arayuz olarak kaydedilmeli: {st.get('betik_sha_sebep')}")
    finally: o.temizle()

@test("ekranda cozumu CLI olan uyari kalmadi", "butunluk")
def t_cli_yonlendirmesi_yok():
    """Sinif: arayuzde bir sorun bildirilip cozumu icin terminale yollamak.
    Bakim islemleri arayuze tasinmisti; bu uyari geride kalmisti."""
    o = Ortam()
    try:
        G = o.modul()
        dogru("butunlukSabitle" in G.HTML, "arayuzde yenileme eylemi olmali")
        dogru('id="s-butunluk"' in G.HTML, "bakim bolumunde durum satiri olmali")
        # Uyari kutusunda ham CLI komutu KALMAMALI
        import re as _re
        kutu = _re.search(r"butunluk === \"DEGISTI\".{0,900}", G.HTML, _re.S)
        dogru(kutu is not None, "uyari kutusu bulunmali")
        dogru("pve-gdrive butunluk --sabitle" not in kutu.group(0),
              "uyari kutusu kullaniciyi CLI'a yonlendirmemeli")
    finally: o.temizle()

@test("dagitim butunluk referansini yeniler", "butunluk")
def t_dagit_sabitler():
    """Yanlis alarm gercek alarmi ise yaramaz hale getirir: her dagitimdan
    sonra 'betik degismis' uyarisi cikiyordu ve degistiren bizdik."""
    kok = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(kok, "dagit.sh"), encoding="utf-8") as f:
        d = f.read()
    dogru("butunluk --sabitle" in d, "dagit.sh referansi yenilemeli")
    i_restart = d.find("systemctl restart pve-gdrive-ui")
    i_sabit = d.find("butunluk --sabitle")
    dogru(0 <= i_restart < i_sabit, "yenileme servis yeniden baslatildiktan SONRA olmali")

@test("komut paneli teshisleri calistirir", "komutlar")
def t_komut_paneli():
    o = Ortam()
    try:
        o.plan()
        ist = o.sunucu(); G = ist.G
        liste = json.load(ist.istek("/api/komutlar"))["komutlar"]
        adlar = {k["ad"] for k in liste}
        for beklenen in ("saglik", "butunluk", "plans", "status", "surum"):
            dogru(beklenen in adlar, f"{beklenen} listede olmali: {adlar}")
        for k in liste:
            dogru(k["etiket"] and k["aciklama"], f"etiket/aciklama bos: {k}")
        for ad in adlar:
            j = json.load(ist.istek("/api/komut?ad=" + ad))
            dogru(j["ok"], f"{ad} calismali: {j}")
            dogru(str(j.get("cikti", "")).strip(), f"{ad} cikti uretmeli: {j}")
        # plans ciktisi gercekten plani gostermeli
        j = json.load(ist.istek("/api/komut?ad=plans"))
        dogru("p1" in j["cikti"], f"plan id ciktida olmali: {j['cikti'][:120]}")
    finally: o.temizle()

@test("komut paneli yalnizca beyaz listeyi calistirir", "komutlar")
def t_komut_beyaz_liste():
    """Kullanici girdisi kabuga gecmemeli. Ad bir sozluk anahtaridir;
    karsiligi onceden tanimli bir Python fonksiyonu."""
    o = Ortam()
    try:
        o.plan()
        ist = o.sunucu()
        for kotu in ["", "rm -rf /", "saglik; id", "../../etc/passwd", "run",
                     "prune", "purgetrash", "serve", "init", "__import__"]:
            j = json.load(ist.istek("/api/komut?ad=" + urllib.parse.quote(kotu)))
            dogru(not j["ok"], f"{kotu!r} calistirilmamali: {j}")
            dogru("bilinmeyen" in j.get("msg", ""), f"acik ret bekleniyor: {j}")
    finally: o.temizle()

@test("yikici islemler komut panelinde YOK", "komutlar")
def t_komut_yikici_yok():
    """Sinif: kolaylik olsun diye eklenen 'tum planlarda calistir' dugmesi,
    olmayan bir tehlike icat eder. Yikici isler plana ozeldir ve plan
    kartinda durur."""
    o = Ortam()
    try:
        G = o.modul()
        for yikici in ("run", "prune", "purgetrash", "emptytrash", "tick"):
            dogru(yikici not in G.KOMUTLAR,
                  f"'{yikici}' komut panelinde olmamali (plana ozel is)")
        # Panelde nerede olduklari yine de yaziyor olmali
        for ipucu in ("plan kartı", "Retention", "Çöpü boşalt"):
            dogru(ipucu in G.HTML, f"'{ipucu}' yonlendirmesi arayuzde olmali")
    finally: o.temizle()

# ============================ KOSUCU ============================

# ============================ SESSIZ KUSURLAR (1.11.7) ============================
@test("vzdump yuzunden atlanan yedek ayni gun yeniden denenir", "cakisma")
def t_atlanan_slot():
    from datetime import datetime, timedelta
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan(wait_for_vzdump=True, vzdump_wait_min=0, run_at="00:00", notify_skipped=True)
        G = o.modul(); p = G.get_plan("p1"); bildirim = []
        G.maybe_report = lambda *a, **k: bildirim.append(a[1])
        durum = lambda: G.pstate(G.read_state(), "p1")
        G.put_pstate("p1", {"last_run": "2026-01-01 00:00:10", "status": "basarili"})
        os.environ["MOCK_VZDUMP"] = "1"
        try:
            G.do_run("p1", "zamanlanmis"); G.do_run("p1", "zamanlanmis")
        finally: os.environ.pop("MOCK_VZDUMP", None)
        s = durum()
        esit(s["status"], "atlandi", "durum")
        dogru(G.is_due(p, s), "atlanan slot sonraki turda yeniden denenmeli")
        esit(len([h for h in s["history"] if h["status"] == "atlandi"]), 1,
             "tekrarlar gecmisi doldurmamali")
        esit(bildirim, ["atlandi"], "tek bildirim gitmeli")
        G.do_run("p1", "zamanlanmis"); s = durum()
        esit(s["status"], "basarili", "vzdump bitince yuklenmeli")
        dogru(not G.is_due(p, s), "tamamlanan slot yeniden calismamali")

        # Gece yarisini gecen bekleme de kaybolmaz; 24 saat sonra biter.
        p["run_at"] = "23:30"; slot = datetime(2026, 8, 8, 23, 30)
        b = {"last_run": "2026-08-07 23:40:00", "atlanan_slot": slot.strftime(G.TS_FMT)}
        dogru(G.is_due(p, b, slot + timedelta(minutes=65)), "00:35'te hala denenmeli")
        dogru(not G.bekleyen_slot(b, slot + timedelta(hours=25)), "sonsuza kadar surmemeli")
        esit(G.planli_slot(p, datetime(2026, 8, 9, 0, 10)), slot, "gece yarisi sonrasi slot dunku")
    finally: o.temizle()

@test("elle baslatilan kosu atlaninca zamanlayici tetiklenmez", "cakisma")
def t_elle_atlanan():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan(wait_for_vzdump=True, vzdump_wait_min=0)
        G = o.modul()
        os.environ["MOCK_VZDUMP"] = "1"
        try: G.do_run("p1", "elle")
        finally: os.environ.pop("MOCK_VZDUMP", None)
        dogru(not G.pstate(G.read_state(), "p1").get("atlanan_slot"), "elle kosu slot birakmamali")
    finally: o.temizle()

@test("BOS KAYNAKTA (disk bagli degil) HICBIR YEDEK SILINMEZ", "retention")
def t_bos_kaynak():
    o = Ortam()
    try:
        for g in (40, 41, 42): o.vzdump_seti("qemu-100", g)
        o.plan(keep_days=1, keep_count=1); G = o.modul()
        G.do_copy(G.get_plan("p1")); once = o.drive()
        dogru(once, "kontrol: Drive'da yedek olmali")
        for ad in os.listdir(o.dump): os.remove(os.path.join(o.dump, ad))
        G.do_run("p1", "test"); s = G.pstate(G.read_state(), "p1")
        esit(s["status"], "HATA", "bos kaynak basari sayilmamali")
        dogru("disk bagli mi" in s["summary"], f"sebep yazmali: {s['summary']}")
        esit(sorted(o.drive()), sorted(once), "Drive'daki yedeklere dokunulmamali")
    finally: o.temizle()

@test("her gun hata veren planda 'gundur basarili yedek yok' uyarisi cikar", "izleme")
def t_basarisiz_gun_sayisi():
    from datetime import datetime, timedelta
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0); o.plan(report_stale_days=2); G = o.modul()
        z = lambda g: (datetime.now() - timedelta(days=g)).strftime(G.TS_FMT)
        hist = [{"time": z(g), "status": "HATA", "summary": ""} for g in range(5)]
        G.put_pstate("p1", {"last_run": z(0), "status": "HATA", "last_ok": z(5), "history": hist})
        dogru("5.0 gundur basarili yedek yok" in G.build_report(G.get_plan("p1"))[0], "uyari cikmali")
        G.put_pstate("p1", {"last_ok": None})
        dogru("En az 4.0 gundur" in G.build_report(G.get_plan("p1"))[0], "hic basari yoksa en az")
        G.put_pstate("p1", {"last_ok": z(1)})
        dogru("gundur basarili yedek yok" not in G.build_report(G.get_plan("p1"))[0],
              "esik dolmadan uyarmamali")
        G.do_run("p1", "test")
        dogru(G.pstate(G.read_state(), "p1").get("last_ok") >= z(0)[:10], "basari kaydedilmeli")
    finally: o.temizle()

@test("istisnayla biten kosu gecmise ve Telegram'a duser", "izleme")
def t_istisna_gecmiste():
    o = Ortam()
    try:
        o.plan(src_dir=os.path.join(o.dump, "yok"), notify_failure=True); G = o.modul(); tg = []
        G.send_mail = lambda *a, **k: True
        G.tg_gonder = lambda m, p=None, **k: tg.append(m)
        G.do_run("p1", "test"); s = G.pstate(G.read_state(), "p1")
        esit([h["status"] for h in s["history"]], ["HATA"], "gecmiste gorunmeli")
        dogru("1 hata" in G.build_report(G.get_plan("p1"))[0], "rapor hatayi saymali")
        dogru(len(tg) == 1 and "kaynak klasor yok" in tg[0], f"Telegram: {tg}")
    finally: o.temizle()

@test("Durdur denince siradaki yedek hedef denenmez", "durdur")
def t_durdur_yedek_hedef():
    o = Ortam()
    try:
        o.vzdump_seti("qemu-100", 0)
        o.plan(remote="gdrive:birincil", yedek_hedefler=["gdrive:yedek1"]); G = o.modul()
        cagri = []
        def sahte(pl):
            cagri.append(pl["remote"]); G.durdur_iste("p1"); return False, 0
        G.do_copy = sahte
        ok, _, _, aktif, _ = G._asama_kopyala(G.get_plan("p1"), "p1")
        esit(cagri, ["gdrive:birincil"], "durdurmadan sonra yeni yukleme baslamamali")
        dogru(not ok and aktif is None, "durdurulan kosu basarili sayilmamali")
        G.durdur_temizle("p1")
    finally: o.temizle()

@test("proxmox-link.sh not okunamazsa hicbir sey yazmaz", "kurulum")
def t_link_not_korur():
    import tempfile, shutil
    d = tempfile.mkdtemp()
    try:
        yazilan = os.path.join(d, "yazilan"); sahte = os.path.join(d, "pvesh")
        open(sahte, "w").write('#!/bin/sh\nif [ "$1" = get ]; then printf "%s" "$NOT_JSON"; exit "$NOT_RC"; fi\n'
                               f'printf "%s" "$4" > "{yazilan}"\n')
        os.chmod(sahte, 0o755)
        def kos(ham, rc="0"):
            if os.path.exists(yazilan): os.remove(yazilan)
            r = subprocess.run(["bash", os.path.join(KOK, "proxmox-link.sh"), "10.0.0.1"],
                               capture_output=True, text=True, timeout=30,
                               env={**os.environ, "PATH": d + os.pathsep + os.environ["PATH"],
                                    "NOT_JSON": ham, "NOT_RC": rc})
            return r.returncode, (open(yazilan).read() if os.path.exists(yazilan) else None)
        for ham, rc in (("", "1"), ("bozuk{", "0"), ("", "0")):
            kod, y = kos(ham, rc)
            dogru(kod != 0 and y is None, f"okuma hatasinda yazmamali: {ham!r} rc={rc} -> {kod}, {y!r}")
        kod, y = kos('{"description": "Onemli not\\n<!-- pve-gdrive --> eski"}')
        esit(kod, 0, "normal durumda calismali")
        dogru("Onemli not" in y and "eski" not in y and "10.0.0.1" in y, f"not korunmali: {y!r}")
        kod, y = kos("{}")
        dogru(kod == 0 and "10.0.0.1" in y, "not alani hic yoksa link yazilmali")
    finally: shutil.rmtree(d)

def main():
    gruplar = {}
    for grup, ad, fn in TESTLER:
        if SUZGEC and not any(s in grup or s in ad for s in SUZGEC): continue
        gruplar.setdefault(grup, []).append((ad, fn))
    if not gruplar:
        print("Eslesen test yok."); return 1
    gecti = kaldi = atlandi = 0
    basla = time.time()
    # Testler surec genelindeki nesneleri yamalar ve geri koymazsa hata
    # SONRAKI teste sicrar; sebebi bulmak zor olur. Her testten sonra kritik
    # global'lerin yerinde oldugunu dogrula.
    import urllib.request as _ur, smtplib as _sm, subprocess as _sp
    # sys.modules["__main__"] de nobette: iki test onu degistirip geri koymuyordu
    # ve hata bambaska bir testte "betik okunamadi" diye ortaya cikiyordu.
    def _simdi():
        return {"urlopen": _ur.urlopen, "SMTP": _sm.SMTP, "SMTP_SSL": _sm.SMTP_SSL,
                "Popen": _sp.Popen, "run": _sp.run,
                "__main__": sys.modules.get("__main__")}
    NOBET = _simdi()

    def nobet_kontrol():
        simdi = _simdi()
        return [ad for ad, deger in NOBET.items() if simdi[ad] is not deger]

    for grup, testler in gruplar.items():
        print(f"\n\033[1m{grup.upper()}\033[0m")
        for ad, fn in testler:
            ortam_yedek = dict(os.environ)
            try:
                fn()
                sizan = nobet_kontrol()
                if sizan:
                    raise AssertionError("surec genelinde yama birakti (temizle() ya da "
                                         "o.yamala() kullan): " + ", ".join(sizan))
                print(f"  \033[32m✓\033[0m {ad}"); gecti += 1
            except AssertionError as e:
                if str(e).startswith("ATLA:"):
                    print(f"  \033[33m•\033[0m {ad} — {str(e)[5:].strip()}"); atlandi += 1
                else:
                    print(f"  \033[31m✗\033[0m {ad}"); kaldi += 1
                    print("      " + str(e).replace("\n", "\n      "))
            except Exception as e:
                print(f"  \033[31m✗\033[0m {ad} — beklenmedik hata: {type(e).__name__}: {e}")
                kaldi += 1
                if AYRINTILI:
                    import traceback; traceback.print_exc()
            finally:
                os.environ.clear(); os.environ.update(ortam_yedek)
                # Sizinti kalmissa bir sonraki testi bozmasin diye onar
                _ur.urlopen = NOBET["urlopen"]; _sm.SMTP = NOBET["SMTP"]
                _sm.SMTP_SSL = NOBET["SMTP_SSL"]
                _sp.Popen = NOBET["Popen"]; _sp.run = NOBET["run"]
    sure = time.time() - basla
    print(f"\n\033[1mSONUC\033[0m  {gecti} gecti, {kaldi} kaldi"
          + (f", {atlandi} atlandi" if atlandi else "") + f"  ({sure:.1f} sn)")
    return 1 if kaldi else 0

if __name__ == "__main__":
    sys.exit(main())
