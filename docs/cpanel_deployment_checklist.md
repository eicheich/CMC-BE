# Deployment Readiness Checklist — Shared cPanel (CloudLinux LVE)

Status: **Siap untuk verifikasi staging setelah `SUPABASE_SECRET_KEY` diisi** (belum di-deploy ke production).
Rujukan arsitektur host: [cpanel_deployment_plan.md](cpanel_deployment_plan.md).

---

## 1. Python Environment & Dependencies
- [ ] Pilih Python **3.12** pada cPanel **Setup Python App** jika tersedia (jika tidak, gunakan `3.11`; minimum `3.10`).
- [ ] Pasang hanya `requirements.txt` dasar (`fastapi`, `uvicorn`, `httpx`, `rapidfuzz`, `pytest`, `PyJWT`, `cryptography`, `a2wsgi`).
- [ ] **Jangan** memasang `requirements-ml.txt` pada Free/shared LVE; pertahankan `CMC_ML_SHADOW=0`.
- [ ] Pastikan wheel `rapidfuzz` dan `cryptography` terpasang bersih di virtualenv cPanel tanpa error kompilasi C.

## 2. Environment Variables (Server-Only)
Atur melalui cPanel **Setup Python App → Environment variables** atau `.env` yang tidak dapat diakses publik (jangan pernah commit ke Git):
- [ ] `SUPABASE_URL=https://<project-ref>.supabase.co`
- [ ] `SUPABASE_PUBLISHABLE_KEY=<sb_publishable_...>`
- [ ] `SUPABASE_SECRET_KEY=<sb_secret_...>` (**wajib diisi di server**; jangan tampilkan atau commit nilainya)
- [ ] `SUPABASE_JWT_ALG=ES256,RS256`
- [ ] `SUPABASE_JWT_SECRET=` (kosongkan untuk `ES256`)
- [ ] `SUPABASE_TIMEOUT_SECONDS=5.0`
- [ ] `GUEST_HASH_SECRET=<random-64-char-hex>`
- [ ] `CROSSREF_CONTACT=<email-kontak-aplikasi>` (disarankan untuk polite pool Crossref)
- [ ] `OPENALEX_API_KEY=` (opsional)

## 3. HTTPS, Cookie & Trusted Proxy
- [ ] Aktifkan HTTPS/SSL pada domain backend dan frontend.
- [ ] Set `GUEST_COOKIE_SECURE=true` (nilai default; pada `.env` dev HTTP lokal gunakan `false`).
- [ ] Set `GUEST_COOKIE_SAMESITE=lax` (jika satu domain/subdomain) atau `none` (jika domain frontend dan backend berbeda; wajib HTTPS).
- [ ] Isi `TRUSTED_PROXY_IPS` dengan IP/CIDR reverse proxy hosting (Apache/Nginx/Cloudflare) bila cPanel meneruskan `X-Forwarded-For`; biarkan kosong jika peer langsung sudah IP klien.

## 4. CORS Production Origin
- [ ] Set `CORS_ORIGINS=https://<domain-frontend-vue3>` (tanpa trailing slash, tanpa `*`).
- [ ] Verifikasi preflight `OPTIONS` mengembalikan `Access-Control-Allow-Credentials: true` dan `Access-Control-Allow-Origin` sesuai origin produksi.

## 5. Startup ASGI / Passenger WSGI Compatibility
- [ ] Jika host memakai Passenger/WSGI: set **Application root** ke folder backend, **startup file** `passenger_wsgi.py`, dan **entry point** `application`; adapter `a2wsgi==1.10.10` sudah ada di `requirements.txt`.
- [ ] Jika host mendukung proses ASGI persisten: jalankan `python -m uvicorn app.main:app --host 127.0.0.1 --port <port>`.

## 6. Connectivity, Resource Limits & Smoke Check
- [ ] Uji `GET /health` → `200 {"status": "ok"}`.
- [ ] Uji `/docs` → `/docs/` → `200` tanpa loop redirect; `docs/` adalah folder fisik di repository.
- [ ] Pastikan document root web tidak menyajikan file aplikasi secara langsung: `HEAD /app/config.py`, `/data/reference/cmc_train_v3.csv`, dan `/.env` harus ditolak atau `404`. Jika file proyek mendapat `200`, pisahkan document root dari application root atau minta host memperbaiki aturan static-file sebelum melayani pengguna.
- [ ] Uji konektivitas keluar HTTPS dari cPanel ke:
  - `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` (`200`, `ES256`)
  - `<SUPABASE_URL>/rest/v1/` (dengan header `apikey: <SUPABASE_SECRET_KEY>`)
  - `api.crossref.org` dan `api.openalex.org`
- [ ] Sinkronisasi waktu (NTP): `app/auth.py` menyertakan toleransi clock-skew `leeway=10` detik pada `jwt.decode`, sehingga drift antar server <= 10 detik tetap aman setelah login Supabase.
- [ ] Perhatikan batas CloudLinux LVE (4 GiB RAM, 1 CPU, 40 entry processes, 100 processes): satu request verifikasi dapat memanggil Crossref/OpenAlex sekuensial (`timeout=8.0s`) yang menahan slot WSGI sementara; pantau penggunaan worker & latency saat smoke test.
- [ ] Ingat kebijakan Supabase Free: project pause otomatis setelah **7 hari tanpa aktivitas** (lakukan resume manual di dashboard jika terjeda).

---

## 7. Prosedur Live E2E Testing (Saat `SUPABASE_SECRET_KEY` & User Test Disetujui)
1. Pastikan `SUPABASE_SECRET_KEY` terisi dan pada dev HTTP lokal `GUEST_COOKIE_SECURE=false`.
2. Jalankan backend lokal: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload`.
3. **Guest E2E:** panggil `POST /api/v1/verifications/guest` dengan cookie jar (`curl -c cookies.txt -b cookies.txt`); verifikasi respons `200`, cookie `HttpOnly` diterima, dan request kedua dengan cookie sama ditolak `429 GUEST_TRIAL_USED`.
4. **Authenticated E2E (user test khusus, bukan akun pribadi/produksi):** login via Supabase Auth untuk memperoleh `access_token` JWT, lalu uji berurutan `GET /api/v1/me` → `GET /api/v1/quota` (`used=0`) → `POST /api/v1/verifications/preview` (`200`, `X-History-Saved: true`) → `GET /api/v1/quota` (`used=1`) → `GET /api/v1/verifications/history` → `GET /api/v1/verifications/{id}` → `DELETE /api/v1/verifications/{id}` (`204`, kuota tetap `used=1`).
