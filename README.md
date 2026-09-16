# Bot Absen Discord

Bot otomatis posting tombol **"Absen Hadir"** tiap jam **06:00 WIB** tanpa perlu ditrigger manual.
Klik tombol → data (tanggal, waktu, nickname, username, user ID, role) langsung masuk ke Google Sheets.
Satu member cuma bisa absen sekali per periode 24 jam (periode dimulai jam 6 pagi, bukan jam 00:00).
Ada juga reminder DM otomatis buat member ber-role tertentu yang belum absen.

Semua pengaturan (channel, role, jam reminder) diatur lewat slash command `/absen ...` di Discord,
nggak perlu edit kode atau redeploy tiap ganti setting.

## Struktur Project

```
main.py            -> entry point, load semua cogs
config.py          -> baca environment variable
sheets.py          -> semua fungsi ke Google Sheets (data absen + config per server)
cogs/absen.py       -> tombol absen + auto-post jam 6 pagi
cogs/settings.py    -> semua slash command /absen ...
cogs/reminder.py    -> reminder DM otomatis
```

## 1. Buat Bot di Discord

1. https://discord.com/developers/applications → **New Application**.
2. Tab **Bot** → **Reset Token** → simpan (buat `DISCORD_TOKEN`).
3. Masih di tab **Bot**, aktifkan **Server Members Intent** (wajib, buat baca role & kirim DM).
4. Tab **OAuth2 → URL Generator**: centang scope `bot` dan `applications.commands`
   (biar slash command muncul), lalu di Bot Permissions centang `Send Messages`,
   `Embed Links`, `Read Message History`. Buka URL yang dihasilkan buat invite bot.

## 2. Setup Google Sheets

1. https://console.cloud.google.com → buat/pilih project.
2. Aktifkan **Google Sheets API** dan **Google Drive API**.
3. Buat **Service Account** → buat **Key** JSON → download.
4. Buat spreadsheet baru, **Share** ke email service account (ada di file JSON,
   formatnya `xxx@xxx.iam.gserviceaccount.com`) dengan akses **Editor**.
5. Copy `SPREADSHEET_ID` dari URL: `.../spreadsheets/d/SPREADSHEET_ID_DISINI/edit`

Bot bakal otomatis bikin 2 tab kalau belum ada: `Absensi` (data absen) dan `Config`
(pengaturan tiap server).

## 3. Konfigurasi Environment Variable

Copy `.env.example` → `.env` buat lokal, isi:

- `DISCORD_TOKEN`
- `SPREADSHEET_ID`
- `GOOGLE_SERVICE_ACCOUNT_JSON` → paste seluruh isi file JSON service account jadi satu baris
  (disarankan, terutama buat Railway). Atau pakai `GOOGLE_SERVICE_ACCOUNT_FILE` kalau testing lokal.

## 4. Jalanin Lokal (opsional, buat testing)

```bash
pip install -r requirements.txt
python main.py
```

## 5. Deploy ke Railway

1. Push project ini ke GitHub repo.
2. Di Railway: **New Project → Deploy from GitHub repo** → pilih repo ini.
3. Railway otomatis detect Python lewat `requirements.txt` + `Procfile`.
4. Masuk tab **Variables**, isi semua environment variable dari langkah 3
   (`DISCORD_TOKEN`, `SPREADSHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`, dst).
5. Deploy. Cek tab **Logs**, pastikan muncul `Bot login sebagai ...` tanpa error.

Karena bot jalan sebagai proses yang terus nyala di Railway, jadwal jam 6 pagi
& reminder jalan otomatis sendiri, gak butuh cron tambahan.

## 6. Cara Pakai Slash Command

Semua diatur lewat `/absen`, cukup jalanin sekali di server (butuh permission Administrator):

| Command | Fungsi |
|---|---|
| `/absen set-channel #channel` | Channel tempat tombol absen otomatis muncul tiap jam 6 pagi |
| `/absen set-role @role` | Role yang wajib absen (dipakai buat reminder) |
| `/absen set-reminder jam:12 menit:0` | Aktifkan reminder DM jam 12:00 WIB buat yang belum absen |
| `/absen reminder-off` | Matikan reminder |
| `/absen status` | Lihat pengaturan saat ini |
| `/absen post-now` | (Testing) munculin tombol absen langsung, gak perlu nunggu jam 6 pagi |

> Catatan: setelah bot pertama kali online, slash command butuh waktu sampai ±1 jam buat
> muncul di semua server (batasan dari Discord kalau sync-nya global). Kalau mau instan
> pas development, bisa kabarin ke gw, nanti gw ubah `bot.tree.sync()` jadi sync per-server.

## Format Data di Sheet "Absensi"

| Guild ID | Absen Day | Tanggal | Waktu | Nickname | Username | User ID | Role |
|---|---|---|---|---|---|---|---|

- **Absen Day**: label periode 24 jam (mulai jam 6 pagi), dipakai buat cegah absen dobel.
- **Role**: role tertinggi member itu pas absen.

## Yang Perlu Lo Putusin/Isi Sendiri

- Isi `.env` / Railway variables sesuai langkah di atas.
- Jalanin `/absen set-channel` dan `/absen set-role` sekali di server biar bot langsung aktif.
- Kalau mau nambah fitur lain nanti (misal rekap mingguan, export, dsb), gampang tinggal
  nambah cog baru di folder `cogs/`.
