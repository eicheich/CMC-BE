# Phase 5A: Authentication, Database & Usage Control Architecture

**Status:** Design record; Phase 5B backend implementation is now present
**Target Biaya Tambahan:** Rp0 (100% Free Tier)
**Scope:** Backend FastAPI, Supabase Auth/PostgreSQL, Keamanan, Kontrak API Frontend Vue 3, dan Kelayakan Free-Tier/cPanel.
**Catatan Repository:** Status repository tetap **NO-GO** untuk merge normal ke `main` sampai pembersihan histori `737cfd8` selesai sesuai `docs/repository_publication_plan.md`.

---

## 1. Architecture Overview

Arsitektur MVP memisahkan tanggung jawab secara tegas agar frontend Vue 3 dapat menggunakan SDK resmi Supabase Auth, sementara FastAPI tetap ringan, stateless, dan kompatibel dengan shared hosting cPanel (Passenger WSGI + `a2wsgi`) tanpa Redis atau background worker.

```text
+-------------------+        HTTPS + Bearer JWT        +-----------------------------+
|   Frontend        | -------------------------------> |   FastAPI Backend           |
|   Vue 3           |                                  |   (cPanel + a2wsgi)         |
|   (supabase-js)   | <------------------------------- |   - JWKS JWT Verification   |
+-------------------+      JSON (Preview / History)    |   - Citation Verification   |
        |                                              |   - Quota & Guest Control   |
        | Auth (SignUp, Login, OAuth, Refresh)         +--------------+--------------+
        v                                                             |
+-------------------+                                                 | httpx (REST/RPC)
|  Supabase Auth    | <---- JWKS (/.well-known/jwks.json) ------------+
|  (Free Tier)      |                                                 |
+-------------------+                                                 v
                                                       +-----------------------------+
+-------------------+                                  |  Supabase PostgreSQL (Free) |
|  Crossref &       | <---- httpx.AsyncClient ---------+  - profiles                 |
|  OpenAlex APIs    |       (timeout=8.0s)             |  - verification_history     |
+-------------------+                                  |  - daily_usage_quotas       |
                                                       |  - guest_trials (backend)   |
                                                       +-----------------------------+
```

### Prinsip Desain Utama
1. **Tidak ada sistem password/JWT kustom:** Registrasi, verifikasi email, login email/password, Google OAuth, refresh token, dan logout ditangani langsung oleh **Supabase Auth** melalui `@supabase/supabase-js` di Vue 3.
2. **Akses Database via `httpx` ke Supabase PostgREST/RPC (tanpa `psycopg2` atau `supabase-py` berat):**
   - `httpx` sudah ada di `requirements.txt`. Menghindari driver Postgres C-extension dan connection pooler persisten mengurangi jejak memori di CloudLinux LVE dan menghindari masalah kompatibilitas wheel di cPanel.
   - **Operasi milik user (`profiles`, `verification_history`, `daily_usage_quotas`):** FastAPI meneruskan `Authorization: Bearer <user_jwt>` + `apikey: <SUPABASE_PUBLISHABLE_KEY>` ke PostgREST/RPC sehingga **RLS PostgreSQL (`auth.uid()`) tetap aktif dan menegakkan isolasi data per user di level database**.
   - **Operasi khusus backend (`guest_trials`):** Tabel ini tidak boleh diakses oleh `anon` maupun `authenticated`. FastAPI mengaksesnya menggunakan `SUPABASE_SECRET_KEY` (atau `service_role` key) yang hanya tersimpan di environment server.
3. **Tanpa Redis & ML Shadow tetap nonaktif default:** Kuota harian dan guest trial disimpan secara atomik di PostgreSQL. `CMC_ML_SHADOW` tetap `0` di produksi cPanel agar deployment dasar tidak memerlukan `scikit-learn`/`pandas`/`joblib`.

---

## 2. Authentication Flow

### Pembagian Tanggung Jawab

| Komponen | Tanggung Jawab |
| :--- | :--- |
| **Vue 3 (`@supabase/supabase-js`)** | Registrasi email/password, halaman callback Google OAuth, resend email verifikasi, login, refresh session otomatis (`autoRefreshToken`), logout (`signOut()`), dan menyertakan `Authorization: Bearer <access_token>` ke request FastAPI. |
| **Supabase Auth (Free)** | Penyimpanan kredensial di `auth.users`, pengiriman email verifikasi (via SMTP Resend), pertukaran kode OAuth Google, penerbitan JWT & refresh token, serta publikasi public key via JWKS. |
| **FastAPI Backend** | Validasi signature/claims JWT pada endpoint terproteksi, otorisasi kepemilikan, eksekusi verifikasi sitasi, penegakan kuota atomik, dan tracking guest trial. **Tidak menyediakan** endpoint `/register`, `/login`, `/logout`, atau `/refresh`. |

### Alur Utama

1. **Email/Password Registration & Verification:**
   - Vue 3 memanggil `supabase.auth.signUp({ email, password, options: { emailRedirectTo } })`.
   - Supabase Auth mengirim email konfirmasi melalui SMTP (Resend Free). User belum mendapat session aktif (jika *Confirm email* diaktifkan di Supabase Auth—**wajib aktif**).
   - Setelah klik tautan verifikasi, Supabase mengarahkan kembali ke URL frontend yang terdaftar di *Redirect URLs*.
2. **Email/Password Login:**
   - Vue 3 memanggil `supabase.auth.signInWithPassword({ email, password })` dan menerima `access_token` + `refresh_token`.
3. **Google OAuth (Dokumentasi untuk Frontend & Konfigurasi Supabase):**
   - Di Google Cloud Console: buat OAuth 2.0 Client ID (Web application), isi Authorized Redirect URI dengan callback Supabase: `https://<project-ref>.supabase.co/auth/v1/callback`.
   - Di Supabase Dashboard: aktifkan provider Google dengan Client ID & Client Secret, serta daftarkan URL callback Vue 3 di *Authentication > URL Configuration > Redirect URLs*.
   - Di Vue 3: panggil `supabase.auth.signInWithOAuth({ provider: 'google', options: { redirectTo: '<FRONTEND_CALLBACK_URL>' } })`. Supabase menangani state/PKCE dan mengembalikan session ke frontend.
4. **Refresh Session & Logout:**
   - Refresh ditangani SDK Vue 3 via `refresh_token` sebelum `access_token` kedaluwarsa.
   - Logout memanggil `supabase.auth.signOut()` di Vue 3 dan menghapus session lokal.
5. **Request ke FastAPI:**
   - Untuk request terautentikasi, Vue 3 mengirim header `Authorization: Bearer <access_token>`.
   - Untuk guest trial, Vue 3 mengirim request tanpa `Authorization` header (membawa cookie `cmc_guest_trial` secara otomatis jika `credentials: 'include'`).

---

## 3. Database Schema

Semua tabel aplikasi berada di schema `public` dengan `auth.users` dikelola sepenuhnya oleh Supabase Auth. Identitas inti (`email`, `email_confirmed_at`) tidak diduplikasi secara berlebihan.

### 3.1 `public.profiles`
Menyimpan profil minimal yang dibutuhkan aplikasi (bukan duplikat `auth.users`).

- **Kolom & Tipe:**
  - `id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE`
  - `display_name text CHECK (display_name IS NULL OR char_length(display_name) <= 100)`
  - `created_at timestamptz NOT NULL DEFAULT now()`
  - `updated_at timestamptz NOT NULL DEFAULT now()`
- **Constraints:** `PRIMARY KEY (id)`, `FOREIGN KEY (id) REFERENCES auth.users(id) ON DELETE CASCADE`.
- **Index:** Primary key `id` sudah terindeks otomatis.
- **Ownership:** Dimiliki oleh user dengan `id = auth.uid()`.
- **Retention Policy:** Dihapus otomatis (`ON DELETE CASCADE`) saat user dihapus dari `auth.users`.
- **RLS Policies:** `SELECT`, `INSERT`, `UPDATE` hanya untuk `TO authenticated` dengan `(select auth.uid()) = id`.
- **Pembuatan Baris:** Trigger `AFTER INSERT ON auth.users` (`SECURITY DEFINER` di schema private/terbatas) atau lazy-upsert saat `GET /api/v1/me` dipanggil pertama kali.

### 3.2 `public.verification_history`
Menyimpan riwayat verifikasi pengguna terautentikasi.

- **Kolom & Tipe:**
  - `id uuid PRIMARY KEY DEFAULT gen_random_uuid()`
  - `user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE`
  - `citation_text text NOT NULL CHECK (char_length(citation_text) BETWEEN 1 AND 2000)`
  - `style text NOT NULL CHECK (style IN ('apa', 'ieee', 'mla', 'chicago', 'harvard', 'vancouver'))`
  - `status text NOT NULL CHECK (status IN ('verified_match', 'possible_match', 'metadata_mismatch', 'not_found', 'verification_unavailable'))`
  - `match_score numeric(5,2) CHECK (match_score IS NULL OR (match_score >= 0 AND match_score <= 100))`
  - `parsed_input jsonb NOT NULL` (berisi `title`, `authors`, `year`, `doi` hasil parser)
  - `best_match jsonb` (hanya field publik `Work`: `title`, `authors`, `year`, `doi`, `source`, `source_url` — **bukan** raw JSON Crossref/OpenAlex)
  - `comparison jsonb NOT NULL`
  - `reasons jsonb NOT NULL DEFAULT '[]'::jsonb`
  - `identity_assessment jsonb`
  - `metadata_assessment jsonb`
  - `created_at timestamptz NOT NULL DEFAULT now()`
- **Constraints:** Check constraints pada panjang `citation_text`, `style`, `status`, dan rentang `match_score`.
- **Index:** `CREATE INDEX idx_verification_history_user_created ON public.verification_history (user_id, created_at DESC);` (mendukung paginasi riwayat per user dan join/RLS cepat).
- **Ownership:** `user_id` merujuk `auth.users(id)`.
- **Retention Policy:** Simpan selama akun aktif atau maksimal **180 hari** (dapat dipangkas secara periodik atau dihapus langsung oleh user via `DELETE /api/v1/verifications/{id}`) untuk menjaga batas database Free 500 MB.
- **RLS Policies:** `SELECT`, `INSERT`, `DELETE` untuk `TO authenticated` dengan `(select auth.uid()) = user_id`. Tidak ada policy `UPDATE` (riwayat verifikasi bersifat immutable).

### 3.3 `public.daily_usage_quotas`
Melacak pemakaian kuota harian terautentikasi (maksimal 10/hari per user berdasarkan tanggal UTC).

- **Kolom & Tipe:**
  - `user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE`
  - `quota_date date NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date)`
  - `used_count integer NOT NULL DEFAULT 0 CHECK (used_count >= 0 AND used_count <= 10)`
  - `updated_at timestamptz NOT NULL DEFAULT now()`
- **Primary Key:** `PRIMARY KEY (user_id, quota_date)`
- **Index:** Primary key komposit `(user_id, quota_date)` sudah optimal untuk lookup dan `ON CONFLICT`.
- **Ownership:** `user_id` merujuk `auth.users(id)`.
- **Retention Policy:** Baris `quota_date < (current_date - interval '30 days')` dapat dibersihkan secara berkala agar tabel tetap kecil.
- **RLS Policies:** `SELECT` hanya untuk `TO authenticated` dengan `(select auth.uid()) = user_id`. Tidak ada akses `INSERT`/`UPDATE`/`DELETE` langsung bagi `anon` atau `authenticated`; seluruh mutasi kuota hanya melalui fungsi RPC atomik.

### 3.4 `public.guest_trials`
Melacak percobaan guest (maksimal 1 kali) tanpa menyimpan data pribadi mentah.

- **Kolom & Tipe:**
  - `id uuid PRIMARY KEY DEFAULT gen_random_uuid()`
  - `cookie_token_hash text UNIQUE` (HMAC-SHA256 dari token cookie `cmc_guest_trial`)
  - `ip_hash text NOT NULL` (HMAC-SHA256 dari IP klien menggunakan `GUEST_HASH_SECRET` server)
  - `attempts integer NOT NULL DEFAULT 1 CHECK (attempts >= 1)`
  - `first_seen_at timestamptz NOT NULL DEFAULT now()`
  - `last_seen_at timestamptz NOT NULL DEFAULT now()`
- **Index:** `CREATE INDEX idx_guest_trials_ip_hash ON public.guest_trials (ip_hash);` dan `CREATE INDEX idx_guest_trials_last_seen ON public.guest_trials (last_seen_at);`
- **Ownership:** Milik sistem backend saja.
- **Retention Policy:** Hapus baris dengan `last_seen_at < now() - interval '30 days'` (mengurangi jejak hash IP dan menjaga ukuran tabel).
- **RLS Policies:** RLS **diaktifkan**, tanpa policy sama sekali untuk `anon` dan `authenticated`, ditambah `REVOKE ALL ON public.guest_trials FROM anon, authenticated;`.

---

## 4. RLS Design

Semua tabel di schema `public` wajib mengaktifkan `ALTER TABLE ... ENABLE ROW LEVEL SECURITY;`.

### Aturan Keamanan Supabase yang Diterapkan
1. **Jangan gunakan `auth.role()`** (deprecated dan rentan jika anonymous sign-ins aktif). Gunakan klausa eksplisit `TO authenticated`.
2. **Bungkus `(select auth.uid())`** di dalam `USING` dan `WITH CHECK` agar planner PostgreSQL mengevaluasi `auth.uid()` sekali per statement, bukan per baris.
3. **Jangan gunakan `user_metadata` untuk otorisasi** karena dapat diubah oleh user melalui SDK.
4. **Kebijakan `UPDATE` wajib memiliki `SELECT`, `USING`, dan `WITH CHECK`** agar `user_id` tidak dapat dipindahkan ke user lain.
5. **Proteksi fungsi RPC kuota:** Fungsi `public.consume_daily_quota()` dan `public.refund_daily_quota()` didefinisikan dengan `SECURITY DEFINER SET search_path = ''`, dicabut haknya dari `PUBLIC` (`REVOKE ALL ON FUNCTION ... FROM PUBLIC;`), hanya diberikan ke `authenticated` (`GRANT EXECUTE ... TO authenticated`), dan membaca `v_user_id := auth.uid()` langsung di dalam body fungsi (menolak jika `NULL`). Dengan pola ini, user tidak bisa memanipulasi `used_count` secara langsung via Data API, sementara eksekusi tetap terikat ke identitas JWT masing-masing.

### Efektivitas RLS terhadap Pola Akses FastAPI
- Karena FastAPI meneruskan **JWT user asli** (`Authorization: Bearer <user_jwt>`) saat memanggil PostgREST/RPC untuk `profiles`, `verification_history`, dan `daily_usage_quotas`, PostgREST menjalankan query dengan role `authenticated` dan klaim JWT user tersebut. Artinya **RLS tetap menjadi garis pertahanan kedua (defense-in-depth)** terhadap bug IDOR di kode Python.
- `SUPABASE_SECRET_KEY` (bypass RLS) **hanya** digunakan oleh FastAPI untuk `guest_trials` yang memang tidak boleh dilihat oleh user maupun `anon`.

---

## 5. JWT Validation Strategy

FastAPI memvalidasi token `Authorization: Bearer <token>` secara lokal menggunakan **JWKS** (`PyJWT[cryptography]`, `jwt.PyJWKClient`):

1. **Endpoint JWKS:** `https://<SUPABASE_PROJECT_REF>.supabase.co/auth/v1/.well-known/jwks.json` (cache in-memory oleh `PyJWKClient` dengan `lifespan` / TTL default untuk menghindari network round-trip tiap request dan mendukung rotasi key otomatis).
2. **Parameter Verifikasi Wajib:**
   - **Signature:** Diverifikasi menggunakan public key yang cocok dengan header `kid` (algoritma asimetris `ES256` / `RS256` sesuai konfigurasi Signing Keys Supabase).
   - **Expiration (`exp`) & `nbf`:** Wajib valid dan belum kedaluwarsa.
   - **Issuer (`iss`):** Harus persis `https://<SUPABASE_PROJECT_REF>.supabase.co/auth/v1`.
   - **Audience (`aud`):** Harus `"authenticated"`.
   - **User Identity (`sub` & `role`):** `sub` wajib UUID valid (menjadi `current_user.id`) dan `role == "authenticated"`. Jika `is_anonymous` bernilai `true`, tolak sebagai `401`/`403`.
3. **Fallback Legacy `HS256` (Sementara jika Project Lama):**
   - Jika project Supabase masih memakai legacy symmetric `HS256` (`jwks.json` mengembalikan `{"keys": []}`), rekomendasikan migrasi ke ECC (`ES256`) di dashboard Supabase Auth. Jika belum dimigrasi, konfigurasi eksplisit via env `SUPABASE_JWT_ALG=HS256` dan `SUPABASE_JWT_SECRET` (hanya di server, tidak pernah otomatis fallback ke `alg=none` atau decode tanpa verifikasi).
4. **Batasan Revokasi Token:** Menghapus atau menonaktifkan user di Supabase tidak langsung membatalkan `access_token` yang belum kedaluwarsa. Pertahankan JWT expiry singkat (default Supabase 3600 detik atau lebih singkat).

---

## 6. Guest Trial Enforcement

Guest memperoleh maksimal **1 trial verification**, maksimal **500 karakter**, tanpa penyimpanan ke `verification_history`.

### Mekanisme Berlapis (Tanpa Redis)
1. **Validasi Panjang Input:** Batas `500` karakter ditegakkan di FastAPI sebelum memanggil DB atau provider eksternal (`422` jika > 500).
2. **Signed/Opaque HttpOnly Cookie (`cmc_guest_trial`):**
   - Saat guest pertama kali berhasil memulai trial, server membuat token acak, menyimpan `HMAC-SHA256(token)` di `guest_trials.cookie_token_hash`, dan mengembalikan cookie `HttpOnly; Secure; SameSite=Lax` (atau `SameSite=None; Secure` jika frontend & backend berbeda domain—lihat Bagian 11).
   - Request berikutnya yang membawa cookie valid langsung ditolak dengan `429`.
3. **Pelacakan Hash IP di PostgreSQL:**
   - Server mengekstrak IP klien (mengambil IP paling kanan yang dipercaya dari header proxy cPanel jika di belakang reverse proxy lokal) lalu menghitung `ip_hash = HMAC-SHA256(GUEST_HASH_SECRET, client_ip)`.
   - Sebelum mengizinkan trial, backend memeriksa `guest_trials` berdasarkan `cookie_token_hash` **atau** `ip_hash`.
4. **Pencegahan Concurrent Race Condition:**
   - Gunakan `INSERT INTO public.guest_trials (...)` dengan constraint `UNIQUE` atau conditional check atomik sebelum verifikasi berjalan; jika `ip_hash` sudah mencapai batas trial (misal `1` per `ip_hash`), request konkuren kedua langsung menerima `429`.
   - Jika kedua provider eksternal gagal (`verification_unavailable`), baris trial dapat dihapus/di-rollback agar guest tidak kehilangan 1-satunya trial karena gangguan Crossref/OpenAlex.

### Batasan Realistis (Wajib Diketahui)
- **Batas 1 kali guest trial tidak dapat dijamin 100% absolut tanpa identitas yang kuat.** Pengunjung yang mengganti IP (VPN/jaringan seluler) sekaligus menghapus cookie/mode incognito tetap dapat memperoleh trial baru.
- Sebaliknya, pengguna di balik NAT bersama (kampus/kantor) berbagi satu `ip_hash`. Jika 1 orang di kampus memakai trial, pengguna lain di IP yang sama dapat terkena batas IP sampai jendela retensi berakhir (atau kebijakan dapat dilonggarkan menjadi misal batas kecil per IP + 1 per cookie—perlu keputusan di Bagian 11).

---

## 7. Atomic Daily Quota Design

- **Batas:** Maksimal **10 verifikasi per hari** per pengguna terautentikasi; maksimal **2.000 karakter** per request.
- **Timezone & Reset:** Menggunakan tanggal kalender **UTC** (`(now() AT TIME ZONE 'UTC')::date`), reset otomatis setiap `00:00:00 UTC`.
- **Pola SQL Atomik (Anti-Race Condition):**
  ```sql
  INSERT INTO public.daily_usage_quotas (user_id, quota_date, used_count)
  VALUES (v_user_id, (now() AT TIME ZONE 'UTC')::date, 1)
  ON CONFLICT (user_id, quota_date)
  DO UPDATE SET
      used_count = public.daily_usage_quotas.used_count + 1,
      updated_at = now()
  WHERE public.daily_usage_quotas.used_count < 10
  RETURNING used_count;
  ```
  Karena PostgreSQL mengunci baris konflik selama `INSERT ... ON CONFLICT DO UPDATE`, dua atau lebih request paralel pada milidetik yang sama akan dieksekusi berurutan pada baris `(user_id, quota_date)`. Jika `used_count` sudah `10`, query mengembalikan **0 baris** dan FastAPI langsung mengembalikan `429 Usage Limit Exceeded`.
- **Kapan Kuota Dihitung & Kebijakan Kegagalan Provider:**
  - **Reserve-before-call, Refund-on-503:** Kuota dipesan (`+1`) secara atomik **sebelum** FastAPI memanggil Crossref/OpenAlex (mencegah 20 request paralel membanjiri API eksternal saat kuota tersisa 1).
  - Jika kedua provider eksternal gagal total (`verification_unavailable` / `503`), FastAPI memanggil `refund_daily_quota()` (`used_count = GREATEST(used_count - 1, 0)`).
  - Jika provider merespons normal (termasuk hasil `not_found`, `metadata_mismatch`, `possible_match`, atau `verified_match`), kuota **tetap terpakai** karena sumber daya verifikasi telah digunakan.

---

## 8. API Contract

### Kompatibilitas Endpoint Lama
- `GET /health` dipertahankan (`{"status": "ok"}`).
- `POST /api/v1/verifications/preview` mempertahankan `PreviewRequest` (`citation`, `style` opsional default `"apa"`) dan seluruh field `PreviewResponse` (`status`, `match_score`, `input`, `best_match`, `comparison`, `reasons`, `identity_assessment`, `metadata_assessment`).

### Endpoint yang Dirancang

| Method & Path | Auth | Deskripsi |
| :--- | :--- | :--- |
| `POST /api/v1/verifications/preview` | Wajib JWT (atau Opsional—lihat catatan di bawah) | Verifikasi sitasi (maks 2.000 char), menegakkan kuota 10/hari UTC, menyimpan ke `verification_history`. |
| `POST /api/v1/verifications/guest` | Publik (Cookie + IP hash) | Verifikasi trial guest (maks 500 char, maks 1 kali), **tidak** menyimpan riwayat. |
| `GET /api/v1/me` | Wajib JWT | Mengembalikan `user_id`, `email` (dari JWT), `display_name` (dari `profiles`), dan ringkasan kuota harian. |
| `PATCH /api/v1/me` | Wajib JWT | Memperbarui `display_name` di `profiles`. |
| `GET /api/v1/quota` | Wajib JWT | Mengembalikan `{ "limit": 10, "used": <int>, "remaining": <int>, "reset_at": "<ISO8601 UTC midnight>" }`. |
| `GET /api/v1/verifications/history` | Wajib JWT | Daftar riwayat verifikasi milik user (`limit` default 20 maks 50, `offset` >= 0), urut `created_at DESC`. |
| `GET /api/v1/verifications/{id}` | Wajib JWT | Detail lengkap satu item riwayat (`PreviewResponse` + `id`, `style`, `created_at`). Mengembalikan `404` jika bukan milik user atau tidak ada (anti-IDOR). |
| `DELETE /api/v1/verifications/{id}` | Wajib JWT | Menghapus satu item riwayat milik user (`204 No Content`). |

> **Catatan kompatibilitas `/preview` vs `/guest`:** Memisahkan `POST /api/v1/verifications/guest` menjaga agar `POST /api/v1/verifications/preview` jelas membutuhkan auth (atau jika frontend saat ini masih memanggil `/preview` tanpa auth, `/preview` dapat tetap menerima request tanpa token sebagai jalur guest 500-char sampai frontend siap). Keputusan ini dicatat di Bagian 11.

### Format Error & Status HTTP

Semua error HTTP mengembalikan JSON konsisten:
```json
{
  "detail": "Pesan ringkas yang aman untuk ditampilkan",
  "code": "QUOTA_EXCEEDED",
  "reset_at": "2026-11-24T00:00:00Z"
}
```

| Status HTTP | Kondisi |
| :--- | :--- |
| `401 Unauthorized` | Header `Authorization` tidak ada/format salah, JWT kedaluwarsa, signature/issuer/audience tidak valid, atau `sub` invalid. |
| `403 Forbidden` | Token valid tetapi email belum terverifikasi (`email_verified` false jika ditegakkan) atau ditolak kebijakan otorisasi/RLS. |
| `422 Validation Error` | Payload invalid: `citation` kosong, > 500 char (guest), > 2000 char (authenticated), `style` tidak dikenal, atau UUID path parameter invalid. |
| `429 Usage Limit Exceeded` | Kuota harian 10/10 tercapai (`code: "DAILY_QUOTA_EXCEEDED"`, sertakan `reset_at` UTC dan header `Retry-After`) atau guest trial sudah terpakai (`code: "GUEST_TRIAL_EXCEEDED"`). |
| `503 External Provider Unavailable` | Crossref dan OpenAlex sama-sama gagal/timeout, atau layanan Supabase Auth JWKS/DB tidak dapat dijangkau sementara. *(Catatan: perlu konfirmasi apakah `/preview` mengembalikan `503` atau tetap `200` dengan `status="verification_unavailable"` demi kompatibilitas frontend lama.)* |

### CORS & Keamanan Data
- `CORSMiddleware` dengan `allow_origins` eksplisit dari env `CORS_ORIGINS` (mis. origin Vue 3 lokal & produksi, **jangan** gunakan `"*"` jika `allow_credentials=True`).
- `allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"]`, `allow_headers=["Authorization", "Content-Type"]`.
- **Minimasi PII:** `best_match` hanya menyimpan 6 field publik model `Work` (tidak menyimpan raw response Crossref/OpenAlex yang sering memuat email afiliasi). IP guest hanya disimpan sebagai HMAC-SHA256. Seluruh secret (`SUPABASE_SECRET_KEY`, `GUEST_HASH_SECRET`, `CORS_ORIGINS`) dimuat via environment variables, tidak pernah di-commit atau dikirim ke frontend.

---

## 9. Free-Tier Feasibility & Risiko Biaya

| Layanan | Batas Paket Gratis (Perlu Verifikasi Sebelum Go-Live) | Risiko Utama & Strategi Mitigasi / Graceful Degradation |
| :--- | :--- | :--- |
| **Supabase Free** | Database **500 MB**, **50.000 MAU**, **5 GB egress/bulan**, maks **2 project aktif**, **otomatis pause setelah 7 hari tanpa aktivitas**. | **Risiko:** Project berhenti merespons jika sepi 7 hari. **Mitigasi:** Retensi riwayat 180 hari + pembersihan kuota/guest >30 hari agar jauh di bawah 500 MB; aktifkan health-check eksternal ringan (mis. cron/uptime monitor gratis) untuk menjaga DB tetap aktif atau siapkan SOP resume manual di dashboard. |
| **Google OAuth** | Gratis tanpa biaya per MAU. | **Risiko:** Mode *Testing* di Google Cloud Console membatasi maks 100 test user dan refresh token cepat kedaluwarsa. **Mitigasi:** Publikasikan OAuth Consent Screen ke mode **Production** (scope non-sensitif `email`, `profile`, `openid` umumnya tidak memerlukan verifikasi berbayar). |
| **SMTP Gratis (Resend Free)** | **3.000 email/bulan**, **100 email/hari** (reset 00:00 UTC), maks **3 verified custom domains**. | **Risiko:** Tanpa domain terverifikasi (DNS SPF/DKIM), Resend hanya mengizinkan pengiriman ke email pemilik akun. Batas 100/hari mengembalikan `429` jika melebihi kapasitas registrasi harian. **Mitigasi:** Pastikan domain aplikasi & DNS siap sebelum konfigurasi SMTP; fallback alternatif gratis jika perlu adalah Brevo Free (300/hari). |
| **Crossref & OpenAlex** | Gratis. Crossref menyarankan header `User-Agent` berisi kontak (`CROSSREF_CONTACT`). OpenAlex memiliki batas harian/rate per IP atau `OPENALEX_API_KEY` gratis. | **Risiko:** Timeout/rate-limit dari provider. **Mitigasi:** Timeout `8.0s` terpasang; kuota user di-refund jika kedua provider gagal (`503` / `verification_unavailable`). |
| **Shared cPanel (CloudLinux LVE)** | 4 GiB RAM, 1 CPU, 40 entry processes, Passenger WSGI + `a2wsgi`. | **Risiko:** `a2wsgi` menjalankan request secara sinkron per worker WSGI; panggilan sekuensial Crossref + OpenAlex hingga 4x (`8.0s`) dapat menahan worker hingga >30 detik. **Mitigasi:** Tetap nonaktifkan ML shadow (`CMC_ML_SHADOW=0`), batasi payload & koneksi `httpx` (timeout pendek/terukur), dan pertimbangkan memparalelkan panggilan Crossref+OpenAlex di fase optimasi berikutnya. |
| **Risiko Upgrade Berbayar** | Supabase Free & Resend Free tidak melakukan auto-upgrade/charge tanpa kartu kredit, tetapi layanan akan **pause/throttle/429** saat batas tercapai. | **Wajib diverifikasi sebelum deploy:** pastikan tidak ada kartu kredit terpasang dengan auto-scaling/pay-as-you-go aktif pada akun Supabase & Resend. |

---

## 10. Phase 5B Implementation Roadmap

### Dependency Minimal Tambahan
Hanya tambahkan **`PyJWT[cryptography]`** ke `requirements.txt` (pin versi saat implementasi). HTTP client tetap memakai `httpx` yang sudah ada.

### Urutan Tahap Implementasi

1. **Tahap 5B.1 — Konfigurasi & Modul Auth JWT (`app/auth.py`, `app/config.py`)**
   - Tambah pembacaan env (`SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`, `GUEST_HASH_SECRET`, `CORS_ORIGINS`) dan verifikator JWKS (`PyJWKClient`).
   - *Unit test:* valid JWT, expired JWT, wrong issuer/audience, invalid signature, missing/malformed header, anonymous user rejection.
   - *Kriteria terima:* Semua skenario token invalid ditolak `401`/`403` tanpa memanggil API eksternal.

2. **Tahap 5B.2 — SQL Migrations & RLS (`supabase/migrations/`)**
   - Buat file migrasi SQL untuk 4 tabel (`profiles`, `verification_history`, `daily_usage_quotas`, `guest_trials`), index, trigger/upsert profil, RLS policies, serta fungsi RPC atomik `consume_daily_quota()` dan `refund_daily_quota()`.
   - *Verifikasi:* Jalankan `supabase db advisors` / audit keamanan RLS.
   - *Kriteria terima:* User A tidak bisa `SELECT`/`DELETE` baris User B; `authenticated` tidak bisa mengubah `used_count` langsung; `anon` tidak bisa membaca `guest_trials`.

3. **Tahap 5B.3 — Repository Layer Supabase via `httpx` (`app/db.py`)**
   - Implementasikan client PostgREST/RPC ringan untuk profil, riwayat, kuota atomik + refund, dan `guest_trials`.
   - *Integration test (mock `httpx.MockTransport`):* reserve kuota berhasil, kuota penuh (`429`), refund saat `503`, IDOR (`404`), dan simulasi concurrent requests menggunakan `asyncio.gather`.
   - *Kriteria terima:* Uji konkurensi memastikan maksimal 10 request lolos dari 15 request paralel.

4. **Tahap 5B.4 — Endpoints & CORS (`app/main.py`, `app/routes.py`, `app/schemas.py`)**
   - Pasang `CORSMiddleware`, tambahkan `/api/v1/me`, `/api/v1/quota`, `/api/v1/verifications/history`, `/api/v1/verifications/{id}`, `/api/v1/verifications/guest`, dan integrasikan auth + kuota pada `/api/v1/verifications/preview`.
   - *Integration test:* Verifikasi backward compatibility `PreviewResponse` dan seluruh status HTTP (`401`, `403`, `422`, `429`, `503`).
   - *Kriteria terima:* Semua test lama (145+) tetap lulus + test Phase 5B baru lulus tanpa internet.

5. **Tahap 5B.5 — Handoff Integrasi ke Developer Frontend**
   - Serahkan dokumen kontrak final berisi: daftar env frontend (`VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`), konfigurasi redirect Google OAuth, contoh header `Authorization: Bearer`, skema payload & error codes (`401`/`403`/`422`/`429`/`503`), serta aturan `credentials: 'include'` untuk guest cookie.

---

## 11. Keputusan yang Masih Membutuhkan Persetujuan

1. **Endpoint Guest vs Unified `/preview`:** Apakah `POST /api/v1/verifications/preview` langsung diwajibkan memakai JWT (dengan endpoint baru `POST /api/v1/verifications/guest` untuk guest), atau `/preview` tetap menerima mode opsional tanpa token selama masa transisi frontend?
2. **Respons Saat Provider Eksternal Gagal pada `/preview`:** Kode saat ini mengembalikan `HTTP 200` dengan `status: "verification_unavailable"`. Apakah kontrak tetap `200` demi kompatibilitas frontend yang sudah ada, atau diubah menjadi `HTTP 503` (dan apakah `guest_trials` langsung di-rollback pada kondisi ini)?
3. **Kebijakan Guest IP di NAT Bersama (Kampus/Kantor):** Apakah batas guest ditetapkan ketat `1` trial per `ip_hash` + `1` per cookie (berisiko memblokir pengguna lain di Wi-Fi kampus yang sama), atau `1` per cookie dengan batas cadangan lebih longgar per `ip_hash` (mis. `3` per `ip_hash` per 24 jam)?
4. **Domain & SMTP Resend:** Apakah sudah tersedia custom domain aktif untuk verifikasi DNS (SPF/DKIM) Resend Free sebelum konfigurasi email verifikasi Supabase?
5. **Mitigasi Supabase 7-Day Pause:** Apakah disetujui menggunakan layanan ping/health-check eksternal gratis (mis. ke endpoint ringan atau jadwal mingguan) agar database Free tidak otomatis pause saat trafik rendah?
