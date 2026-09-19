# Bot Absen Discord

Bot otomatis posting tombol **"Absen Hadir"** tiap jam **06:00 WIB**, selamanya, tanpa perlu
ditrigger manual lagi. Teks pesan dan role yang di-tag bisa diatur bebas lewat command, disetting
sekali aja terus kepake terus tiap hari.

Klik tombol → data (tanggal, waktu, nickname, username, user ID, role) langsung masuk ke Google
Sheets. Satu member cuma bisa absen sekali per periode 24 jam (periode dimulai jam 6 pagi, bukan
jam 00:00). Ada juga reminder DM otomatis buat member ber-role tertentu yang belum absen.

Semua pengaturan (channel, role yang di-tag, teks pesan, jam reminder) diatur lewat slash
command `/absen ...` di Discord, nggak perlu edit kode atau redeploy tiap ganti setting.

## Struktur Project

```
main.py            -> entry point, load semua cogs
config.py          -> baca environment variable
sheets.py          -> semua fungsi ke Google Sheets (data absen + config per server)
cogs/absen.py       -> tombol absen + auto-post jam 6 pagi (pesan custom + tag role)
cogs/settings.py    -> semua slash command /absen ...
cogs/reminder.py    -> reminder DM otomatis
cogs/autoreact.py   -> auto-react emoji per channel, lewat /autoreact ...
cogs/license.py     -> generate license card driver, lewat /license generate
assets/license/     -> 5 file PNG template (1 per tier lisensi)
assets/fonts/       -> font buat teks & angka di kartu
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
2. Aktifkan **Google Sheets API** dan **Google Drive API** (APIs & Services → Library).
3. Buat spreadsheet baru di Google Sheets (pakai akun Google lo sendiri, gak perlu di-share
   ke mana-mana).
4. Copy `SPREADSHEET_ID` dari URL: `.../spreadsheets/d/SPREADSHEET_ID_DISINI/edit`

Bot bakal otomatis bikin 2 tab kalau belum ada: `Absensi` (data absen) dan `Config`
(pengaturan tiap server).

### Auth ke Google: 2 opsi

**Kalau muncul error "Service account key creation is disabled"** pas bikin Service
Account Key (kebijakan security dari Google, sering muncul di project baru/organisasi),
pakai **Cara A — OAuth akun pribadi**:

1. Di **APIs & Services → OAuth consent screen**: pilih **External**, isi nama app bebas,
   email support & developer = email lo, lanjut terus. Di step **Test users**, tambahin
   email Google lo sendiri.
2. Di **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   Application type = **Desktop app** → Create. Catat `Client ID` dan `Client Secret`-nya.
3. Buka `get_refresh_token.py` di project ini, isi `CLIENT_ID` dan `CLIENT_SECRET`.
4. Di terminal Codespaces:
   ```bash
   pip install google-auth-oauthlib --break-system-packages
   python get_refresh_token.py
   ```
5. Codespaces bakal munculin notifikasi buat buka port yang di-forward di browser —
   klik itu, login pakai akun Google pemilik spreadsheet, klik **Allow**
   (kalau muncul warning "unverified app", klik **Advanced → Go to (nama app) (unsafe)**,
   ini aman karena app-nya punya lo sendiri).
6. Script bakal nge-print 3 baris: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`,
   `GOOGLE_OAUTH_REFRESH_TOKEN` — copy semua ke Railway Variables nanti.

**Kalau bikin Service Account Key normal aja tanpa error**, pakai **Cara B — Service
Account** seperti biasa: buat Service Account → buat Key JSON → **Share** spreadsheet ke
email service account-nya (format `xxx@xxx.iam.gserviceaccount.com`) dengan akses
**Editor** → isi `GOOGLE_SERVICE_ACCOUNT_JSON` dengan isi file JSON-nya.

## 3. Konfigurasi Environment Variable

Copy `.env.example` → `.env` buat lokal, isi:

- `DISCORD_TOKEN`
- `SPREADSHEET_ID`
- Salah satu set auth Google: `GOOGLE_OAUTH_CLIENT_ID` + `GOOGLE_OAUTH_CLIENT_SECRET` +
  `GOOGLE_OAUTH_REFRESH_TOKEN` (Cara A), atau `GOOGLE_SERVICE_ACCOUNT_JSON` (Cara B) —
  lihat bagian "Auth ke Google" di atas.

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
| `/absen set-role @role` | Role yang bakal di-tag tiap absen muncul (juga dipakai buat reminder) |
| `/absen set-message pesan:...` | Custom teks yang muncul di atas tombol absen |
| `/absen set-reminder jam:12 menit:0` | Aktifkan reminder DM jam 12:00 WIB buat yang belum absen |
| `/absen reminder-off` | Matikan reminder |
| `/absen status` | Lihat pengaturan saat ini |
| `/absen post-now` | (Testing) munculin tombol absen langsung, gak perlu nunggu jam 6 pagi |

> Catatan: setelah bot pertama kali online, slash command butuh waktu sampai ±1 jam buat
> muncul di semua server (batasan dari Discord kalau sync-nya global).

**Setup sekali di awal, jalan selamanya:**
```
/absen set-channel #absensi
/absen set-role @Member
/absen set-message pesan:Jangan lupa absen sebelum jam 8 ya guys!
```
Setelah 3 command itu, bot bakal otomatis posting tombol absen tiap jam 6 pagi WIB ke channel
itu, nge-tag role itu, pakai pesan itu — tanpa perlu disentuh lagi kecuali mau ganti settingnya.

## Format Data di Sheet "Absensi"

| Guild ID | Absen Day | Tanggal | Waktu | Nickname | Username | User ID | Role |
|---|---|---|---|---|---|---|---|

- **Absen Day**: label periode 24 jam (mulai jam 6 pagi), dipakai buat cegah absen dobel.
- **Role**: role tertinggi member itu pas absen.

## Yang Perlu Lo Putusin/Isi Sendiri

- Isi `.env` / Railway variables sesuai langkah di atas.
- Jalanin `/absen set-channel`, `/absen set-role`, dan `/absen set-message` sekali di server
  biar bot langsung aktif selamanya.
- Kalau mau nambah fitur lain nanti (misal rekap mingguan, export, dsb), gampang tinggal
  nambah cog baru di folder `cogs/`.

## 7. Fitur Auto-React

Bot bisa otomatis kasih reaksi emoji ke **setiap** pesan yang masuk di channel tertentu.
Tiap channel bisa punya daftar emoji sendiri-sendiri, dan gak ada batas jumlah emoji dari
sisi bot (batas max reaksi per pesan tetap ngikutin limit Discord, sekitar 20).

| Command | Fungsi |
|---|---|
| `/autoreact set channel:#chat emojis:🔥 😂 <:pepehype:123...>` | Set/ganti daftar emoji buat 1 channel (pisah pakai spasi) |
| `/autoreact add-emoji channel:#chat emoji:🎉` | Tambah 1 emoji ke daftar yang udah ada di channel itu |
| `/autoreact remove-channel channel:#chat` | Matiin auto-react di channel itu |
| `/autoreact list` | Lihat semua channel yang lagi aktif auto-react-nya |

Buat emoji custom server, ketik `:namaemoji` terus pilih dari daftar autocomplete Discord
biar otomatis kekonversi jadi format `<:nama:id>` yang valid.

## 8. Fitur License Card Generator

Generate kartu lisensi driver (JPG) otomatis dari data poin di spreadsheet + foto & logo
yang di-upload member sendiri pas jalanin command.

### Setup

1. Spreadsheet data lisensinya **terpisah** dari spreadsheet absen. Struktur kolomnya
   (baris 1 = judul, baris 2 = header, data mulai baris 3):
   `Nickname | Absen | Poster | Klasemen | WDC | Total Poin | Lisensi`
2. Share spreadsheet itu ke akun yang sama yang dipakai buat auth Google (email
   `client_email` di JSON service account, atau akun OAuth pribadi lo) dengan akses
   minimal **Viewer**.
3. Copy ID spreadsheet-nya dari URL, isi ke `LICENSE_SPREADSHEET_ID` di environment
   variable (Railway atau `.env`).
4. Kolom **Lisensi** harus persis salah satu dari 5 nilai ini (gak case-sensitive):
   `Amateur`, `Bronze`, `Silver`, `Gold`, `Super License`. Kalau nilainya typo/gak cocok,
   command bakal nolak generate daripada salah nempelin desain tier.

### Cara pakai

```
/license generate nickname:MOREPP race_number:71 team:Cadillac avatar:<upload foto> logo:<upload logo>
```

- **nickname**: harus persis sama kayak di spreadsheet (bot cari case-insensitive)
- **race_number**: angka besar yang muncul di belakang foto
- **team**: nama tim, diketik manual
- **avatar**: foto driver, **wajib PNG tanpa background** (transparan), biar nyatu rapi ke kartu.
  Ukurannya otomatis nyesuain (auto-fit) — foto gede di-zoom out, foto kecil di-zoom in,
  gak akan pernah kepotong.
- **logo**: logo tim, PNG (idealnya transparan juga)
- **tier** *(opsional)*: pilihan dropdown Amateur/Bronze/Silver/Gold/Super License

Bot otomatis ambil data poin (WDC, Klasemen/Accumulative Point Tier III, Absen, Upload
Poster, Total Poin) dari spreadsheet berdasarkan nickname, milih desain sesuai tier di
kolom Lisensi, tempel foto & logo, terus kirim hasilnya sebagai file PNG.

**Kalau nickname-nya belum terdaftar di spreadsheet**, bot gak nolak generate — tinggal
isi parameter `tier` manual pas jalanin command-nya. Sekalian bisa isi poin manual lewat
parameter `wdc`, `klasemen`, `absen`, `poster` (default 0 kalau gak diisi) — **Total Poin
di kartu otomatis dijumlahin sendiri** dari ke-4 angka itu, gak perlu diisi manual. Kalau
nickname-nya KETEMU di spreadsheet, semua parameter manual ini diabaikan (data spreadsheet
yang menang).

### Kalau mau adjust posisi/tampilan

Semua koordinat (posisi avatar, logo, teks, tabel poin, dst) ada di bagian atas
`cogs/license.py` sebagai konstanta (`AVATAR_BOX`, `NICKNAME_POS`, dst) — tinggal ubah
angkanya kalau template diganti atau posisinya mau digeser. Warna per tier ada di
`TIER_CONFIG`.

Status font per elemen:
- **Race number** → `LeagueSpartan-Black.ttf` (asli, open source/SIL OFL, aman dipakai)
- **Total poin** → `Magz.otf` (asli, tapi sumbernya dari situs font gratisan pihak ketiga
  tanpa lisensi jelas — pakai dengan risiko sendiri, ganti ke font lain kalau khawatir)
- **Nickname & nama tim** → `Boldonse-Regular.ttf` (pengganti, karena font asli "Cortado"
  eksklusif Canva dan gak ketemu filenya)
- **Angka di tabel poin** → `BigShoulders-Bold.ttf` (pengganti, karena font asli "Mokoto"
  gak ketemu file gratisnya)

Kalau nemu file `.ttf`/`.otf` buat Cortado atau Mokoto, taruh di `assets/fonts/` dan
update path `FONT_DISPLAY`/`FONT_NUMBER` di `cogs/license.py`.
