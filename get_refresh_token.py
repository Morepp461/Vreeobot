"""
JALANIN SEKALI AJA di Codespaces/komputer lo (bukan di server Railway), buat
dapetin refresh token akun Google pribadi. Setelah dapet hasilnya, 3 nilai yang
di-print di bawah tinggal di-paste ke Environment Variables di Railway.

Cara pakai:
1. pip install google-auth-oauthlib --break-system-packages
2. Isi CLIENT_ID dan CLIENT_SECRET di bawah (dari OAuth Client ID tipe "Desktop app"
   yang lo buat di Google Cloud Console > APIs & Services > Credentials).
3. python get_refresh_token.py
4. Codespaces bakal munculin notif "Open in Browser" buat port yang di-forward -> klik itu.
5. Login pakai akun Google yang PUNYA/PEMILIK spreadsheet-nya, lalu Allow.
6. Copy 3 baris yang di-print ke Railway > Variables.
"""
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

CLIENT_ID = "ISI_CLIENT_ID_DARI_GOOGLE_CLOUD"
CLIENT_SECRET = "ISI_CLIENT_SECRET_DARI_GOOGLE_CLOUD"

client_config = {
    "installed": {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}

flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
creds = flow.run_local_server(port=0)

print("\n=== SIMPAN 3 NILAI INI KE RAILWAY > VARIABLES ===")
print("GOOGLE_OAUTH_CLIENT_ID     =", CLIENT_ID)
print("GOOGLE_OAUTH_CLIENT_SECRET =", CLIENT_SECRET)
print("GOOGLE_OAUTH_REFRESH_TOKEN =", creds.refresh_token)
