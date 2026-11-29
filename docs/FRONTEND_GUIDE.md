# Check My Citation — Frontend Onboarding Guide (Vue 3)

Selamat datang di tim **Check My Citation (CMC)**. Dokumen ini menjelaskan konteks produk, aturan bisnis, alur pengguna, dan panduan UX bagi developer frontend **Vue 3** agar dapat langsung membangun aplikasi tanpa harus membaca riwayat atau kode backend.

Untuk rincian teknis endpoint, payload JSON, header, dan contoh `fetch`, gunakan dokumen pendamping [frontend_api_contract.md](frontend_api_contract.md).

---

## 1. Project Overview

**Check My Citation (CMC)** adalah aplikasi web untuk membantu mahasiswa, peneliti, dan penulis akademik memeriksa kesesuaian metadata satu referensi akademik (judul, penulis, tahun, dan DOI) terhadap basis data ilmiah tepercaya, yaitu **Crossref** dan **OpenAlex**.

### Masalah & Tujuan MVP
- **Masalah:** Penulis sering keliru menyalin tahun, nama penulis, atau DOI—atau mengutip referensi yang tidak eksis/tercampur dari alat bantu penulisan. Pengecekan manual satu per satu memakan waktu.
- **Target Pengguna:** Mahasiswa, peneliti, dosen, dan editor akademik.
- **Tujuan MVP:** Menyediakan pengecekan referensi cepat untuk tamu (guest trial) serta pengalaman terautentikasi dengan kuota harian dan riwayat verifikasi tersimpan.
- **Arsitektur Teknologi:**
  - **Frontend:** Vue 3 (SPA terpisah) + `@supabase/supabase-js` untuk autentikasi.
  - **Backend:** FastAPI (Python) untuk parsing sitasi (gaya `apa`, `ieee`, `mla`, `chicago`, `harvard`, `vancouver`), pengambilan metadata Crossref/OpenAlex, mesin verifikasi rule-based, dan kontrol kuota.
  - **Auth & Database:** Supabase Auth (Email/Password & Google OAuth) dan Supabase PostgreSQL.

> **Catatan Ruang Lingkup MVP:** Backend saat ini hanya memverifikasi **satu teks sitasi per request**. Belum ada fitur upload file/PDF, batch verification, atau endpoint update profil (`PATCH /api/v1/me` belum tersedia; `GET /api/v1/me` bersifat read-only).

---

## 2. MVP Features

| Fitur | Ketersediaan & Batasan Aktual |
| :--- | :--- |
| **Guest Citation Verification** | Verifikasi tanpa login melalui `POST /api/v1/verifications/guest`. Dibatasi 500 karakter, tanpa penyimpanan riwayat. |
| **Email/Password Authentication** | Registrasi, verifikasi email, login, refresh session, dan logout ditangani langsung oleh Supabase Auth SDK di Vue 3. |
| **Google OAuth** | Login Google via `supabase.auth.signInWithOAuth` (redirect callback ditangani di Vue 3). |
| **Authenticated Citation Verification** | Verifikasi untuk user login melalui `POST /api/v1/verifications/preview`. Maksimal 2.000 karakter, otomatis tersimpan ke history jika provider merespons normal. |
| **Daily Verification Quota** | Maksimal 10 verifikasi per hari UTC per user, ditampilkan melalui `GET /api/v1/quota`. |
| **Verification Result Display** | Menampilkan `status`, `match_score`, perbandingan per field (`comparison` & `metadata_assessment`), penilaian identitas (`identity_assessment`), kandidat terbaik (`best_match`), dan daftar `reasons`. |
| **Verification History** | Daftar riwayat milik user (`GET /api/v1/verifications/history`), diurutkan terbaru (`created_at DESC`) dengan paginasi `limit`/`offset`. |
| **Verification Detail** | Melihat hasil lengkap satu item riwayat (`GET /api/v1/verifications/{id}`). |
| **Delete Verification History** | Menghapus satu item riwayat milik user (`DELETE /api/v1/verifications/{id}`). Penghapusan tidak mengembalikan kuota harian. |

---

## 3. User Roles & Business Rules

### Guest (Belum Login)
- **Panjang input:** Maksimal **500 karakter** (non-blank).
- **Batas trial:** Maksimal **1 verifikasi berhasil** per cookie browser (`cmc_guest_trial`, `HttpOnly`).
- **Retry saat gangguan provider:** Jika kedua provider metadata gagal (`verification_unavailable`), guest memperoleh maksimal **2 kali retry** (total 3 percobaan) menggunakan cookie yang sama sebelum ditolak.
- **Batas jaringan (anti-abuse):** Maksimal **3 guest aktif** dan **9 total percobaan** per IP dalam jendela 24 jam.
- **Riwayat:** Tidak memiliki verification history di database.

### Authenticated User (Sudah Login)
- **Panjang input:** Maksimal **2.000 karakter** (non-blank).
- **Kuota harian:** Maksimal **10 verifikasi per hari** per user, direset otomatis setiap **`00:00:00 UTC`**.
- **Aturan pengurangan kuota:** Kuota berkurang untuk hasil `verified_match`, `possible_match`, `metadata_mismatch`, dan `not_found`. Jika kedua provider gagal (`verification_unavailable`), kuota otomatis dikembalikan (refund). Input tidak valid (`422`) tidak memakan kuota.
- **Riwayat:** Seluruh hasil (kecuali `verification_unavailable`) tersimpan di PostgreSQL dan hanya dapat diakses/dihapus oleh pemiliknya.

---

## 4. Verification Results

Backend mengembalikan salah satu dari 5 nilai `status`. Penting untuk **tidak** menyebut `match_score` sebagai "persentase kebenaran" atau "probabilitas referensi asli"—`match_score` (`0–100`) hanyalah skor kemiripan berbobot terhadap kandidat `best_match`.

| `status` | Arti Sebenarnya | Rekomendasi Tampilan UI |
| :--- | :--- | :--- |
| `verified_match` | Judul, penulis, tahun, dan/atau DOI cocok kuat dengan kandidat dari Crossref/OpenAlex. | Badge hijau ("Metadata Cocok"); tampilkan tautan `best_match.source_url` dan detail perbandingan. |
| `possible_match` | Kandidat cukup relevan, tetapi ada data yang tidak lengkap (mis. inisial/tahun/DOI tidak tersedia) sehingga identitas belum 100% pasti. | Badge kuning/amber ("Kemungkinan Cocok"); minta user memeriksa sendiri detail kandidat `best_match`. |
| `metadata_mismatch` | Kandidat ditemukan (atau DOI mengarah ke suatu karya), namun ada ketidaksesuaian pada judul, penulis, tahun, atau DOI. | Badge oranye/merah lembut ("Ketidaksesuaian Metadata"); wajib tampilkan `reasons` dan cek `identity_assessment.result` (`same` = karya sama dengan salah ketik metadata, `different` = DOI merujuk ke karya berbeda). |
| `not_found` | Tidak ditemukan kandidat yang relevan di Crossref/OpenAlex. **Bukan bukti bahwa referensi palsu** (bisa karena salah ketik parah, buku/prosiding lokal, atau belum terindeks). | Badge abu-abu ("Tidak Ditemukan"); jelaskan secara netral bahwa referensi tidak ditemukan pada sumber yang diperiksa. |
| `verification_unavailable` | Baik Crossref maupun OpenAlex sedang gagal/timeout. Kuota atau jatah guest trial otomatis dikembalikan. | Banner informasi ("Layanan Metadata Sementara Tidak Tersedia"); sarankan coba beberapa saat lagi, tanpa mengurangi kuota. |

---

## 5. User Flow

1. **Guest mencoba verifikasi:** Guest membuka landing page → memasukkan teks sitasi (<= 500 char) & memilih `style` → frontend memanggil `POST /api/v1/verifications/guest` dengan `credentials: "include"` → hasil verifikasi tampil.
2. **Guest kehabisan trial:** Guest mencoba verifikasi lagi → backend mengembalikan `429` (`GUEST_TRIAL_USED` / `GUEST_RETRY_LIMIT_EXCEEDED` / `GUEST_IP_*`) → UI menampilkan ajakan daftar/login gratis untuk mendapat kuota 10 verifikasi/hari.
3. **Register & Login:** User membuka halaman Register/Login → mendaftar dengan email/password (lalu verifikasi email) atau klik tombol "Masuk dengan Google" (OAuth callback Vue 3) melalui Supabase Auth SDK.
4. **Verifikasi terautentikasi & Kuota:** Setelah login, frontend mengambil `GET /api/v1/me` dan `GET /api/v1/quota` → saat user mengirim sitasi (<= 2.000 char), frontend memanggil `POST /api/v1/verifications/preview` dengan header `Authorization: Bearer <access_token>` → tampilkan hasil dan perbarui sisa kuota (`GET /api/v1/quota`).
5. **History, Detail & Hapus:** User membuka daftar riwayat (`GET /api/v1/verifications/history`), klik satu item untuk detail lengkap (`GET /api/v1/verifications/{id}`), atau klik hapus (`DELETE /api/v1/verifications/{id}`) dengan konfirmasi UI (kuota tidak berubah).
6. **Logout:** User klik Logout → frontend memanggil `supabase.auth.signOut()`, membersihkan state session lokal, dan kembali ke mode guest.

---

## 6. Suggested Pages & Components

Struktur berikut adalah **rekomendasi arsitektur UI** (bukan requirement baku backend; modal/drawer reusable dapat menggantikan halaman terpisah):

- **Landing / Verification Page:** Hero ringkas + form input sitasi (`textarea` dengan penghitung karakter dinamis: 500 untuk guest, 2.000 untuk user login), selector `style` (`apa` default), tombol verifikasi, dan panel **Verification Result** langsung di bawah form.
- **Login & Register Pages (plus `/auth/callback`):** Form email/password, tombol Google OAuth, pesan instruksi cek email verifikasi setelah sign-up, serta handler callback session OAuth Supabase.
- **Dashboard / Verification History:** Ringkasan profil (`GET /api/v1/me`), widget sisa kuota harian + waktu reset UTC (`GET /api/v1/quota`), daftar riwayat berpaginasi (`has_more`), dan aksi hapus per baris.
- **Verification Result Card (Reusable Component):** Dipakai di landing page maupun halaman terautentikasi untuk menampilkan badge `status`, `match_score` (dengan label "Skor Kemiripan Metadata"), tabel `metadata_assessment`, `reasons`, dan tautan `best_match.source_url`.
- **History Detail (Page atau Modal/Drawer):** Menampilkan seluruh detail satu item dari `GET /api/v1/verifications/{id}` memakai komponen Verification Result Card yang sama.

---

## 7. Important UX States

| Kondisi | Perilaku UI yang Disarankan |
| :--- | :--- |
| **Loading Verification** | Nonaktifkan tombol submit, tampilkan indikator loading; proses ke Crossref/OpenAlex dapat memakan waktu beberapa detik. |
| **Empty History** | Tampilkan empty state ramah dengan ajakan melakukan verifikasi pertama (hindari tampilan tabel kosong tanpa konteks). |
| **Invalid Input (`422`)** | Validasi di sisi client sebelum submit (non-blank, batas 500/2.000 char, `style` valid) serta tampilkan pesan jelas jika backend mengembalikan `422`. |
| **Daily Quota Exceeded (`429`)** | Tampilkan pesan kuota 10/hari habis, konversi waktu `reset_at` (UTC) ke zona waktu lokal user, dan nonaktifkan sementara tombol verifikasi. |
| **Guest Trial Used (`429`)** | Tampilkan ajakan login/register (jangan tampilkan error teknis); bedakan pesan jika `GUEST_RETRY_LIMIT_EXCEEDED` atau `GUEST_IP_LIMIT_EXCEEDED`. |
| **Provider Unavailable** | Jika `status === "verification_unavailable"` atau HTTP `503`, jelaskan layanan metadata eksternal/database sedang gangguan dan kuota tidak terpotong. |
| **Unauthorized / Expired Session (`401` / `403`)** | Coba refresh session Supabase; jika gagal atau `403` anonymous, bersihkan state user dan arahkan ke halaman Login. |
| **Network Failure** | Tangkap kegagalan `fetch` (offline/CORS/timeout), tampilkan tombol coba lagi tanpa kehilangan teks input user. |
| **History Save Failed (`X-History-Saved: false`)** | **Tetap tampilkan hasil verifikasi `200 OK`** dan jangan mengulang request `/preview` otomatis (kuota sudah terpakai); tampilkan toast/banner kecil bahwa riwayat gagal tersimpan sementara. |

> **Prinsip Etika UI:** Jangan pernah menampilkan hasil verifikasi sebagai jaminan mutlak bahwa suatu referensi valid atau palsu—posisikan sebagai alat bantu pengecekan kecocokan metadata terhadap Crossref dan OpenAlex.

---

## 8. Frontend Integration Notes

- **Vue 3 & Supabase Auth SDK:** Gunakan `@supabase/supabase-js` dengan `VITE_SUPABASE_URL` dan `VITE_SUPABASE_PUBLISHABLE_KEY`. Jangan membuat form atau endpoint auth kustom di luar Supabase.
- **JWT Bearer:** Ambil `session.access_token` dari Supabase SDK dan kirim sebagai `Authorization: Bearer <access_token>` ke seluruh endpoint authenticated.
- **Guest Cookie (`credentials: "include"`):** Wajib aktif pada request `/api/v1/verifications/guest` (atau `withCredentials: true` di Axios) agar cookie `HttpOnly` `cmc_guest_trial` tersimpan di browser dan terkirim saat retry.
- **CORS & Security:** Pastikan origin frontend lokal (`http://localhost:5173`) dan domain produksi terdaftar di `CORS_ORIGINS` backend. **Jangan pernah menaruh `SUPABASE_SECRET_KEY`, `SUPABASE_JWT_SECRET`, atau `GUEST_HASH_SECRET` di repo atau env frontend.**
- **Kontrak Teknis Lengkap:** Selalu rujuk [frontend_api_contract.md](frontend_api_contract.md) untuk schema JSON, daftar error `code`, paginasi, dan snippet `fetch`.

---

## 9. Frontend Definition of Done

- [ ] Seluruh alur utama berjalan: guest verify, redirect ke register/login saat trial habis, login email/Google, authenticated verify, lihat kuota, lihat history & detail, hapus history, dan logout.
- [ ] Batas karakter (500 guest / 2.000 login) dan 6 pilihan `style` tervalidasi di UI sebelum submit.
- [ ] Seluruh 5 `status` verifikasi dirender akurat tanpa mengklaim kebenaran mutlak atau menyamakan `match_score` dengan probabilitas.
- [ ] Widget kuota menampilkan `used`/`limit` dan waktu `reset_at` (UTC dikonversi ke waktu lokal).
- [ ] Seluruh UX states (loading, empty history, `422`, `429`, `401/403`, `503`, offline, dan `X-History-Saved: false`) tertangani dengan rapi.
- [ ] Tidak ada backend secret key pada kode atau environment frontend (`VITE_*`).
- [ ] Tampilan responsif dan nyaman digunakan di desktop maupun mobile.
