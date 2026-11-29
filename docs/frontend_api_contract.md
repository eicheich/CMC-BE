# Check My Citation — Backend API Contract & Vue 3 Frontend Integration Guide

Dokumen ini adalah kontrak API resmi untuk developer frontend **Vue 3** (`Check My Citation`).
Semua endpoint di bawah prefix `/api/v1` mengembalikan JSON UTF-8.

---

## 1. Base URL & Environment Variables

### Base URL Backend
- **Development lokal:** `http://127.0.0.1:8000`
- **Production:** URL domain/subdomain backend cPanel (HTTPS wajib, tanpa trailing slash).

### Frontend Vue 3 (Aman untuk Publik / Browser)
```env
VITE_API_BASE_URL=http://127.0.0.1:8000
VITE_SUPABASE_URL=https://<project-ref>.supabase.co
VITE_SUPABASE_PUBLISHABLE_KEY=<sb_publishable_...>
```
> **Wajib:** Jangan pernah menyimpan `SUPABASE_SECRET_KEY`, `SUPABASE_JWT_SECRET`, atau `GUEST_HASH_SECRET` di frontend.

### Backend (`.env` Server)
- `CORS_ORIGINS`: daftar origin frontend dipisah koma, mis. `http://localhost:5173,https://app.domainanda.com` (wildcard `*` otomatis ditolak karena `allow_credentials=true`).
- `GUEST_COOKIE_SECURE`: `false` saat development HTTP lokal (`http://localhost:5173`), wajib `true` pada produksi HTTPS.
- `GUEST_COOKIE_SAMESITE`: `lax` jika frontend & backend satu domain/subdomain; gunakan `none` (dengan HTTPS `Secure=true`) jika lintas domain.

### Konfigurasi Supabase Auth & Google OAuth (Di Dashboard)
1. **Authentication → URL Configuration:** isi `Site URL` dan tambahkan URL callback Vue 3 ke `Redirect URLs` (mis. `http://localhost:5173/auth/callback` dan URL produksi).
2. **Google OAuth:** di Google Cloud Console, set Authorized Redirect URI ke `https://<project-ref>.supabase.co/auth/v1/callback`. Di Vue 3 gunakan `supabase.auth.signInWithOAuth({ provider: 'google', options: { redirectTo } })`.
3. **Email Verification, Login, Refresh & Logout:** ditangani langsung oleh `@supabase/supabase-js` (`signUp`, `signInWithPassword`, `getSession`, `refreshSession`, `signOut`). FastAPI tidak menyediakan endpoint login/register/logout.

---

## 2. Aturan Umum Request & Headers

- **Authenticated Endpoints:** wajib mengirim header:
  ```http
  Authorization: Bearer <supabase_session.access_token>
  Content-Type: application/json
  ```
- **Guest Endpoint (`/api/v1/verifications/guest`):** tidak mengirim `Authorization`, tetapi **wajib** menyertakan kredensial cookie (`fetch(..., { credentials: "include" })` atau Axios `withCredentials: true`) agar cookie `HttpOnly` `cmc_guest_trial` tersimpan dan dikirim ulang saat retry.
- **CORS Headers:** backend mengizinkan method `GET, POST, DELETE, OPTIONS`, header `Authorization, Content-Type`, dan mengekspos header `Retry-After` serta `X-History-Saved`.

---

## 3. Daftar Endpoint

| Method | Path | Auth | Deskripsi |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Publik | Health check backend. |
| `POST` | `/api/v1/verifications/guest` | Publik (Cookie) | Verifikasi tamu (maks 500 char, tanpa history). |
| `POST` | `/api/v1/verifications/preview` | Wajib JWT | Verifikasi user login (maks 2.000 char, kuota 10/hari UTC, simpan history). |
| `GET` | `/api/v1/me` | Wajib JWT | Profil user saat ini. |
| `GET` | `/api/v1/quota` | Wajib JWT | Status kuota harian UTC user saat ini. |
| `GET` | `/api/v1/verifications/history` | Wajib JWT | Daftar riwayat verifikasi user (`created_at DESC`, paginasi). |
| `GET` | `/api/v1/verifications/{id}` | Wajib JWT | Detail lengkap satu riwayat verifikasi milik user. |
| `DELETE` | `/api/v1/verifications/{id}` | Wajib JWT | Hapus satu riwayat milik user (tidak mengembalikan kuota). |

---

## 4. Spesifikasi & Contoh JSON

### 4.1 `GET /health`
**Response `200 OK`:**
```json
{ "status": "ok" }
```

### 4.2 `POST /api/v1/verifications/guest`
- **Batas input:** `citation` wajib non-blank, `1..500` karakter. `style` opsional (default `"apa"`): `"apa" | "ieee" | "mla" | "chicago" | "harvard" | "vancouver"`.
- **Aturan trial:** maksimal **1 verifikasi berhasil** per cookie `cmc_guest_trial`, maksimal **2 retry** jika kedua provider gagal (`verification_unavailable`), serta batas cadangan **3 guest aktif** dan **9 total attempt** per IP per 24 jam.

**Request:**
```json
{
  "citation": "Vaswani, A., et al. (2017). Attention Is All You Need.",
  "style": "apa"
}
```

**Response `200 OK`:** (sama persis dengan `PreviewResponse` di bawah, disertai header `Set-Cookie: cmc_guest_trial=...; HttpOnly; SameSite=lax; Max-Age=2592000; Path=/`).

### 4.3 `POST /api/v1/verifications/preview`
- **Batas input:** `citation` `1..2000` karakter non-blank, `style` opsional (default `"apa"`).
- **Aturan kuota:** **10 verifikasi/hari** per user (reset `00:00:00 UTC`). Jika hasil `verification_unavailable`, kuota otomatis di-refund dan tidak masuk history. Hasil `not_found` / `metadata_mismatch` tetap memakai kuota.
- **Header tambahan:** `X-History-Saved: true` (atau `false` jika penyimpanan history gagal sementara).

**Response `200 OK` (`PreviewResponse`):**
```json
{
  "status": "verified_match",
  "match_score": 98.0,
  "input": {
    "raw_citation": "Vaswani, A., et al. (2017). Attention Is All You Need.",
    "title": "Attention Is All You Need",
    "authors": ["Vaswani, A."],
    "year": 2017,
    "doi": null
  },
  "best_match": {
    "title": "Attention Is All You Need",
    "authors": ["Ashish Vaswani"],
    "year": 2017,
    "doi": "https://doi.org/10.5555/3295222.3295349",
    "source": "openalex",
    "source_url": "https://openalex.org/W2626778328"
  },
  "comparison": {
    "title_similarity": 100.0,
    "author_match": 95.0,
    "year_match": true,
    "doi_match": null
  },
  "reasons": [
    "Title similarity: 100.0%.",
    "Author similarity: 95.0%.",
    "Publication year matches."
  ],
  "identity_assessment": {
    "result": "same",
    "reason": "Title and other metadata support the same publication."
  },
  "metadata_assessment": {
    "title": "match",
    "authors": "match",
    "year": "match",
    "doi": "unavailable"
  }
}
```
> **Catatan UI:** `status` bernilai salah satu dari `"verified_match"`, `"possible_match"`, `"metadata_mismatch"`, `"not_found"`, atau `"verification_unavailable"`. Status `"not_found"` bukan bukti referensi palsu, dan pada `"metadata_mismatch"` periksa `identity_assessment.result` (`"same" | "different" | "uncertain"`).

### 4.4 `GET /api/v1/me`
**Response `200 OK`:**
```json
{
  "id": "11111111-1111-1111-1111-111111111111",
  "email": "user@example.edu",
  "display_name": null,
  "created_at": "2026-11-23T01:00:00Z",
  "updated_at": "2026-11-23T01:00:00Z"
}
```
*(Jika profil belum tersedia, `display_name`, `created_at`, dan `updated_at` bernilai `null`.)*

### 4.5 `GET /api/v1/quota`
**Response `200 OK`:**
```json
{
  "used": 3,
  "remaining": 7,
  "limit": 10,
  "reset_at": "2026-11-24T00:00:00Z"
}
```

### 4.6 `GET /api/v1/verifications/history?limit=20&offset=0`
- **Query Params:** `limit` (`1..50`, default `20`), `offset` (`0..10000`, default `0`). Diurutkan `created_at DESC`.

**Response `200 OK`:**
```json
{
  "items": [
    {
      "id": "22222222-2222-2222-2222-222222222222",
      "citation_text": "Vaswani, A., et al. (2017). Attention Is All You Need.",
      "style": "apa",
      "status": "verified_match",
      "match_score": 98.0,
      "best_match": {
        "title": "Attention Is All You Need",
        "authors": ["Ashish Vaswani"],
        "year": 2017,
        "doi": null,
        "source": "openalex",
        "source_url": "https://openalex.org/W2626778328"
      },
      "created_at": "2026-11-23T06:30:00Z"
    }
  ],
  "limit": 20,
  "offset": 0,
  "has_more": false
}
```

### 4.7 `GET /api/v1/verifications/{id}`
- `{id}` harus UUID valid (`422` jika format bukan UUID; `404` jika tidak ada atau milik user lain).

**Response `200 OK`:**
```json
{
  "id": "22222222-2222-2222-2222-222222222222",
  "citation_text": "Vaswani, A., et al. (2017). Attention Is All You Need.",
  "style": "apa",
  "status": "verified_match",
  "match_score": 98.0,
  "input": { "raw_citation": "...", "title": "...", "authors": ["..."], "year": 2017, "doi": null },
  "best_match": { "title": "...", "authors": ["..."], "year": 2017, "doi": null, "source": "openalex", "source_url": "..." },
  "comparison": { "title_similarity": 100.0, "author_match": 95.0, "year_match": true, "doi_match": null },
  "reasons": ["..."],
  "identity_assessment": { "result": "same", "reason": "..." },
  "metadata_assessment": { "title": "match", "authors": "match", "year": "match", "doi": "unavailable" },
  "created_at": "2026-11-23T06:30:00Z"
}
```

### 4.8 `DELETE /api/v1/verifications/{id}`
- **Response `204 No Content`** (body kosong). Menghapus history **tidak** menambah `remaining` kuota. `404` jika tidak ditemukan atau milik user lain.

---

## 5. Error Response Contract

Semua error domain backend mengembalikan struktur `detail` JSON:
```json
{
  "detail": {
    "detail": "Daily verification quota exceeded.",
    "code": "DAILY_QUOTA_EXCEEDED",
    "reset_at": "2026-11-24T00:00:00Z"
  }
}
```

| Status | `code` | Penanganan Disarankan di Vue 3 |
| :--- | :--- | :--- |
| `401` | `MISSING_AUTH_HEADER`, `MALFORMED_AUTH_HEADER`, `TOKEN_REJECTED`, `TOKEN_EXPIRED`, `INVALID_SIGNATURE`, `INVALID_CLAIMS`, `INVALID_SUBJECT`, `INVALID_TOKEN` | Refresh session Supabase atau arahkan user ke halaman login. |
| `403` | `ANONYMOUS_USER_FORBIDDEN`, `FORBIDDEN_ROLE`, `FORBIDDEN_DB_ACCESS` | Tolak session anonymous atau akses ditolak RLS; minta login email/Google. |
| `404` | `VERIFICATION_NOT_FOUND` | Tampilkan state item tidak ditemukan / sudah dihapus. |
| `422` | *(validasi Pydantic standar: `detail` berupa array error)* | Tampilkan validasi form (mis. >500 char untuk guest, >2000 char untuk user login). |
| `429` | `DAILY_QUOTA_EXCEEDED` | Tampilkan batas 10/hari tercapai + waktu `reset_at` (UTC) / header `Retry-After`. |
| `429` | `GUEST_TRIAL_USED`, `GUEST_RETRY_LIMIT_EXCEEDED`, `GUEST_IP_LIMIT_EXCEEDED`, `GUEST_IP_ATTEMPT_LIMIT_EXCEEDED` | Ajak guest untuk daftar/login gratis agar mendapat kuota 10/hari. |
| `503` | `SERVICE_MISCONFIGURED`, `DATABASE_AUTH_FAILED`, `DATABASE_UNAVAILABLE`, `AUTH_UNAVAILABLE`, `JWKS_UNAVAILABLE` | Tampilkan pesan layanan sementara tidak tersedia; coba lagi nanti. |

---

## 6. Instruksi Integrasi Vue 3 & Contoh Kode (`fetch`)

### A. Perilaku Header `X-History-Saved`
- Pada `POST /api/v1/verifications/preview`, backend mengembalikan `X-History-Saved: true` jika riwayat tersimpan, atau `X-History-Saved: false` jika penyimpanan ke `verification_history` gagal sementara.
- **Aturan di Vue 3:** Jika `X-History-Saved === "false"`, tetap tampilkan hasil verifikasi `200 OK` kepada user dan **jangan** mengulang request `/preview` otomatis (karena kuota sudah terpakai dan verifikasi sudah selesai); cukup tampilkan pemberitahuan ringan bahwa riwayat gagal tersimpan.

### B. Contoh Authenticated Verification (`Authorization: Bearer`)
```js
const API_BASE = import.meta.env.VITE_API_BASE_URL;

export async function verifyAuthenticated(accessToken, citation, style = "apa") {
  const res = await fetch(`${API_BASE}/api/v1/verifications/preview`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${accessToken}`,
    },
    body: JSON.stringify({ citation, style }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const retryAfter = res.headers.get("Retry-After");
    throw { status: res.status, ...err.detail, retryAfter };
  }

  const historySaved = res.headers.get("X-History-Saved") !== "false";
  const data = await res.json();
  return { data, historySaved };
}
```

### C. Contoh Guest Verification (`credentials: "include"`)
```js
const API_BASE = import.meta.env.VITE_API_BASE_URL;

export async function verifyAsGuest(citation, style = "apa") {
  const res = await fetch(`${API_BASE}/api/v1/verifications/guest`, {
    method: "POST",
    credentials: "include", // Wajib agar cookie HttpOnly cmc_guest_trial tersimpan dan terkirim ulang
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ citation, style }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw { status: res.status, ...err.detail };
  }
  return res.json();
}
```
*(Jika memakai Axios, gunakan `withCredentials: true` pada request `/api/v1/verifications/guest`.)*
