# Vreeobot

Vreeobot adalah bot Discord berbasis `discord.py` untuk mengelola komunitas dan operasional server balap. Bot memuat fitur melalui modul/cog di folder `cogs/`, sementara data operasional utamanya dikelola melalui Google Sheets. Supabase juga digunakan sebagai database pendamping untuk sinkronisasi data dan mendukung perpindahan pembacaan data secara bertahap.

## Fitur utama

Fitur yang dimuat oleh `main.py` meliputi:

- **Absensi dan reminder**: tombol absensi terjadwal, pengaturan per server, dan reminder.
- **Pengelolaan komunitas**: onboarding, recruitment, community, pro community, custom commands, dan automod.
- **Ticket**: sistem tiket berbasis thread beserta kategori, role, dan log.
- **Driver dan balapan**: license card, market value, paddock, hasil balapan, analitik balapan, championship chance, dan notifikasi berita balap.
- **Kalender dan highlight**: pengaturan kalender ronde serta highlight pesan.
- **Leaderboard dan premium**: leaderboard, premium center, serta fitur administrasi.
- **Dashboard web**: modul dashboard yang dimuat sebagai cog Discord.

Daftar modul yang aktif saat startup ada di `INITIAL_EXTENSIONS` dalam `main.py`. Jika sebuah extension gagal dimuat, bot akan mencatat error di log dan tetap mencoba menjalankan extension lainnya.

## Arsitektur data

### Google Sheets

Google Sheets masih menjadi **sumber data utama (source of truth)** untuk alur yang belum dipindahkan. Spreadsheet dan worksheet terpisah dapat digunakan untuk:

- Absensi dan konfigurasi server
- Data lisensi driver
- Data development dan members
- Market Value
- Kalender, highlight, tiket, serta log fitur terkait

ID spreadsheet dan nama worksheet dikonfigurasi melalui environment variables. Jangan memasukkan credential atau ID privat ke README atau commit ke repository.

### Supabase

Supabase PostgreSQL digunakan untuk menyimpan salinan/sinkronisasi data dan mendukung proses migrasi pembacaan secara bertahap. Implementasi saat ini di `sheets.py` menyebut sinkronisasi sebagai **best-effort shadow sync**; Google Sheets tetap menjadi sumber data utama sampai proses cutover dilakukan.

Environment variables terkait:

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `SUPABASE_READ_MODE`

Mode pembacaan yang dikenali kode:
- `off`: pembacaan Supabase tidak diaktifkan.
- `shadow`: mengaktifkan helper pemeriksaan mode shadow.
- `read`: mengaktifkan pembacaan Supabase pada alur yang sudah mendukungnya.

Service role key memiliki hak akses tinggi. Simpan hanya sebagai secret di environment server seperti Railway, jangan pernah mengeksposnya ke client, log, atau repository.

## Struktur project

- `main.py` — entry point, konfigurasi bot, dan daftar extension/cog.
- `config.py` — membaca environment variables.
- `sheets.py` — akses Google Sheets, cache pembacaan, dan helper integrasi Supabase.
- `race_news.py` — pembuatan dan pengelolaan berita balapan.
- `cogs/` — fitur Discord yang dipisahkan per modul.
- `assets/license/` — template kartu lisensi.
- `assets/fonts/` — font untuk kartu lisensi.
- `requirements.txt` — dependency Python.
- `Procfile` — perintah proses default Railway.

## Menjalankan secara lokal

Gunakan Python yang kompatibel dengan dependency di `requirements.txt`.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Di Windows PowerShell, aktifkan environment dengan:

```powershell
.venv\\Scripts\\Activate.ps1
```

Buat file `.env` berdasarkan `.env.example`, lalu isi variable yang diperlukan untuk fitur yang ingin dijalankan. Minimal, bot membutuhkan `DISCORD_TOKEN` dan konfigurasi Google Sheets yang sesuai.

## Konfigurasi environment

### Discord

- `DISCORD_TOKEN` — token bot dari Discord Developer Portal.

Aktifkan **Server Members Intent** dan **Message Content Intent** di Discord Developer Portal jika diperlukan oleh fitur yang digunakan. Pastikan permission bot sesuai kebutuhan channel, thread, role, dan command.

### Google Sheets

- `SPREADSHEET_ID` — spreadsheet operasional utama.
- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `GOOGLE_OAUTH_REFRESH_TOKEN`
- **atau** `GOOGLE_SERVICE_ACCOUNT_JSON`
- `GOOGLE_SERVICE_ACCOUNT_FILE` — fallback untuk development lokal.

Pilih salah satu metode autentikasi Google: OAuth atau service account. Pastikan akun yang digunakan memiliki akses yang sesuai ke spreadsheet.

Spreadsheet tambahan yang digunakan oleh fitur tertentu:

- `LICENSE_SPREADSHEET_ID`
- `MARKET_SPREADSHEET_ID`
- `DEVELOPMENT_SPREADSHEET_ID`
- `MEMBERS_SPREADSHEET_ID`

Nama worksheet dapat diatur lewat variable seperti `ABSEN_SHEET_NAME`, `CONFIG_SHEET_NAME`, `AUTOREACT_SHEET_NAME`, `CALENDAR_SHEET_NAME`, `HIGHLIGHT_SHEET_NAME`, `LICENSE_SHEET_NAME`, `MARKET_SHEET_NAME`, `MEMBERS_SHEET_NAME`, dan `DEVELOPMENT_CONFIG_SHEET_NAME`. Nama default dan variable tambahan tersedia di `config.py` serta `.env.example`.

## Deploy ke Railway

Deployment produksi dikelola dari project dan service yang dikonfigurasi di Railway. Repository ini menyediakan `Procfile` dengan perintah default:

```procfile
worker: python main.py
```

Langkah umum:

1. Hubungkan repository ini ke service Railway yang memang digunakan untuk bot.
2. Atur start command dan environment variables sesuai konfigurasi service yang ada.
3. Masukkan token Discord, kredensial Google, ID spreadsheet, dan variable Supabase yang diperlukan sebagai Railway Variables/secrets.
4. Deploy dan periksa log startup.
5. Pastikan log menunjukkan bot berhasil login, extension penting berhasil dimuat, dan tidak ada error berulang pada integrasi eksternal.

Jangan membuat service produksi baru hanya berdasarkan nama service lama atau service yang tidak digunakan. Gunakan project/service aktif yang sudah dikonfigurasi untuk bot.

## Troubleshooting

- **Bot tidak login**: periksa `DISCORD_TOKEN` dan log startup.
- **Slash command tidak muncul**: periksa log sinkronisasi command tree dan permission/integration settings Discord.
- **Extension gagal dimuat**: cari `EXTENSION LOAD FAILED` di log Railway; bot dapat tetap online meski satu extension gagal.
- **Google Sheets mengembalikan HTTP 429**: kuota request per menit terlampaui. Kurangi pembacaan berulang, manfaatkan cache, dan gabungkan request jika memungkinkan.
- **Supabase shadow sync gagal**: periksa `SUPABASE_URL`, service role key, konektivitas, schema, dan log error. Karena sync bersifat best-effort, verifikasi data tujuan sebelum menganggap sinkronisasi berhasil.
- **Fitur tertentu tidak aktif**: periksa environment variables, permission Discord, konfigurasi per server, dan log extension terkait.

## Keamanan

- Jangan commit `.env`, token Discord, OAuth refresh token, service account JSON, atau Supabase service role key.
- Simpan credential sebagai secret di Railway dan gunakan akses minimum yang diperlukan.
- Jangan menonaktifkan RLS atau menambahkan policy database secara massal tanpa memeriksa kebutuhan akses setiap tabel.
- Sebelum mengubah sumber data dari Google Sheets ke Supabase, verifikasi konsistensi data, perilaku baca/tulis, dan jalur rollback.
