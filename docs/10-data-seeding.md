# 10 — Örnek Veri: Kaggle Eşlemesi ve Lisanslar (NFR-05, PDF Tablo 3.2)

## Lisans doğrulaması (2026-11-13, Kaggle API `datasets/view`, `licenseName` alanı)
| Veri seti | Kaggle lisansı | PDF'teki durum | Not |
|---|---|---|---|
| mexwell/gym-check-ins-and-user-metadata | **CC0: Public Domain** | CC0 (doğrulanmış) | Sentetik veri, 4 CSV |
| niharika41298/gym-exercise-data | **CC0: Public Domain** | CC0 (Kaggle meta verisi) | İçerik web'den toplanmış; asıl kaynağın telif durumu belirsiz |
| ambarishdeb/gym-exercises-dataset | **CC0: Public Domain** | "doğrulanmamış" | Artık doğrulandı. İçerik yine web'den toplanmış |
| hassaan2580/churn-prediction-gym-members-dataset | **CC0: Public Domain** | CC0 (doğrulanmış) | |

**Uyarı:** Kaggle'daki lisans, veri setini yükleyenin beyanıdır. Egzersiz setleri web'den toplanmış metin içerdiği için yalnızca akademik ders projesinde kullanılır ve kaynak raporda belirtilir. `instructions` metni olduğu gibi yayımlanmaz.

## Teslim notu: egzersiz verisinin kaynağı ve lisansı (araştırma 2026-11-17)
- **Kaynak:** Kaggle, `niharika41298/gym-exercise-data` (`megaGymDataset.csv`, 2918 satır; Title, Desc, Type, BodyPart, Equipment, Level, Rating). Yükleyenin açıklamasına göre veri "çeşitli internet kaynaklarından kazınmış ham veri"dir; hangi siteden alındığı belirtilmemiş ([Baselight kaydı](https://baselight.app/u/kaggle/dataset/niharika41298_gym_exercise_data)).
- **Lisans:** Kaggle'da **CC0: Public Domain** — bu, yükleyenin beyanıdır. Kazınmış metinlerin asıl sahibinin bu lisansı verdiğine dair kanıt yok; ticari egzersiz siteleri içeriklerini kendi fikri mülkiyetleri olarak saklı tutar (ör. [Bodybuilding.com kullanım koşulları](https://health.bodybuilding.com/terms-of-service)). Hukuki görüş değildir.
- **Projedeki kullanım:** `exercise_name`, kas grubu, ekipman ve seviye (olgusal alanlar) ile `instructions` (= `Desc` serbest metni) yalnız yerel veritabanına yüklenir. `instructions` yalnız personelin egzersiz düzenleme formunda görünür; üye ekranlarında gösterilmez. Depoda gerçek `Desc` metni yoktur (testler el yapımı CSV kullanır; CSV'ler `data/kaggle/` altında gitignore'da) — 2026-11-17'de depodaki tüm dosyalar 400 gerçek açıklamaya karşı tarandı, eşleşme 0.
- **Teslim raporunda yazılacak cümle:** "Exercise reference data: Kaggle dataset *Gym Exercise Dataset* by niharika41298 (CC0 as declared on Kaggle), originally scraped from public fitness websites; used only for this non-commercial course project, descriptions are not redistributed."
- **Herkese açık bir dağıtımda** (production): `Desc` metni yüklenmemeli ya da ekip kendi açıklamalarını yazmalı; olgusal alanlar (ad, kas grubu, ekipman, seviye) kalabilir.

## Egzersiz kaynağı (docs/04 K43 (4), 2026-12-21)
- **Kaynak:** [hasaneyldrm/exercises-dataset](https://github.com/hasaneyldrm/exercises-dataset) `data/exercises.json` (1 324 egzersiz). Kod ve veri **MIT** ("Copyright (c) 2026 Hasan Emir Yıldırım"). `data/exercises-dataset/` altına konur (gitignore'da).
- **İki kaynak birlikte (kullanıcı kararı 2026-12-21):** megaGym her zaman yüklenir; MIT listesi yalnız **ekler**. Ad eşleme anahtarı büyük/küçük harf ve noktalama duyarsızdır (`exercise_key`: "3/4 Sit-up" = "3/4 sit up"). Tabloda olan egzersiz olduğu gibi kalır; yalnız `instructions` boşsa MIT adımlarıyla doldurulur (yazılı talimat asla ezilmez). Diğer MIT egzersizleri eklenir. Gerçek dosyalarda: megaGym 2 874 ayrı ad, MIT 1 316, ortak 132, eklenen ~1 184 → toplam ~4 058.
- **Yollar:** boş veritabanında `seed_kaggle_data ... --exercises-json data/exercises-dataset/exercises.json`; seed'lenmiş veritabanında silmeden `import_exercises --json data/exercises-dataset/exercises.json --database-name <POSTGRES_DB>` (yalnız ekler, tek audited transaction, ikinci çalıştırma hiçbir şey değiştirmez).
- **Görseller:** `images/` ve `videos/` MIT kapsamında **değildir** (© Gym visual, LICENSE "MEDIA EXCEPTION"); indirilmez, depoya ve teslim ZIP'ine girmez.
- **Eşleme:** `name` → `exercise_name` (kelime başları büyük harf; aynı anahtarlı tekrarlar atlanır, ilk satır kalır), `target` → `target_muscle_group`, `equipment` → `equipment_required`, `instruction_steps.en` → `instructions` (numaralı adımlar). Kas grubu ve ekipman megaGym sözcüklerine çevrilir ki tek filtre iki kaynağı da bulsun (`MIT_TARGET`, `MIT_EQUIPMENT`: abs → Abdominals, pectorals → Chest, delts → Shoulders, upper back → Middle Back, quads → Quadriceps, spine → Lower Back, levator scapulae → Neck, cardiovascular system → Cardio; body weight → Body Only, kettlebell → Kettlebells, band → Bands, stability ball → Exercise Ball, ez barbell → E-Z Curl Bar, roller → Foam Roll, leverage/smith/sled machine → Machine); eşi olmayanlar kendi adıyla kalır (ör. Serratus Anterior, Weighted). `difficulty_level`: MIT'te yok; eklenen satırlarda NULL (NFR-05), eşleşen satırlarda megaGym değeri kalır.
- **Üyeye gösterim:** MIT talimatları üyeye gösterilebilir; megaGym `Desc` metinleri için aşağıdaki kısıt sürer. Bir satırın talimatı MIT'ten geldiyse numaralı adım biçimindedir ("1. ...").
- **Teslim raporunda yazılacak cümle:** "Exercise reference data: *exercises-dataset* by Hasan Emir Yıldırım (MIT License); exercise media from that repository is not used."
- **Kas haritası (docs/04 K43 (4)):** `static/img/bodymap.svg`, [react-native-body-highlighter](https://github.com/HichamELBSI/react-native-body-highlighter) yol verisi (MIT, © 2022 ELABBASSI Hicham; lisans metni dosyanın içinde). Rapor cümlesi: "Muscle body map drawn from *react-native-body-highlighter* by ELABBASSI Hicham (MIT License)."

## Sütun eşlemesi
| Kaynak CSV → sütun | Hedef tablo.sütun |
|---|---|
| users.csv: gender, birthdate, sign_up_date | users.gender, birth_date, joined_at (ad-soyad kaynaktan alınmaz, aşağıda üretilir) |
| subscription_plans.csv: subscription_plan, price_per_month | membership_plans.plan_name, price |
| gym_locations.csv: location, facilities | rooms_facilities.room_name, equipment_summary |
| checkin_checkout_history.csv: checkin_time, checkout_time, calories_burned | attendance_checkins.checkin_time, checkout_time, calories_estimated |
| megaGymDataset.csv: Title, BodyPart, Equipment, Level, Desc | exercises.exercise_name, target_muscle_group, equipment_required, difficulty_level, instructions |
| gym_members_dataset.csv: Phone_Number, Join_Date | users.phone, member_subscriptions.start_date |
| gym_members_dataset.csv: Favorite_Exercise, Total_Weight_Lifted_kg | **Doğrudan yazılmaz**; set bazlı logların dağılımı için temel olarak kullanılır |

## Dosya adları ve veri temizliği (Kart K, 2026-11-16)
Komut her kaynak için tek dosya bekler; docs/10 adı ya da Kaggle arşivindeki gerçek ad kabul edilir: `users.csv` | `users_data.csv`, `gym_locations.csv` | `gym_locations_data.csv`, `checkin_checkout_history.csv` | `checkin_checkout_history_updated.csv` (diğer üçü aynı). İki ad birden varsa, dosya ya da eşlenen bir sütun yoksa komut hiçbir şey yazmadan durur. Gerçek veri profili: users 5000, plans 3, locations 10, check-in 300 000, megaGym 2918, gym_members 150 satır.

| Sorun | Kural |
|---|---|
| `gender` = `Non-binary` (490) | `Other` (users CHECK yalnız Male/Female/Other) |
| Tekrarlanan ad-soyad (kaynakta 13 ad × 13 soyad: 5000 üyeye 145 ad) | **Üretilir** (kullanıcı kararı 2026-11-17): her üyeye tekil Türkçe ad + soyad; ad cinsiyete göre (Male/Female havuzu; Other ve boş → ortak/unisex havuz), soyad ortak havuzdan. Sabit tohumlu karıştırma, kaynak id sırasıyla (`apps/core/seed_names.py`); havuzlar çakışmaz, tam ad hiç tekrarlanmaz |
| `age` doğum tarihiyle tutarsız | Kullanılmaz (`birth_date` doğum tarihinden) |
| Kayıttan önceki ziyaret (42 932) | Atlanır (üye değildi; `sign_up_date` değiştirilmez) |
| Aynı kullanıcı + aynı giriş saati | Kaynakta önceki satır kalır |
| Önceki ziyaretin çıkışından önce başlayan ziyaret | Atlanır (aynı kişi iki yerde olamaz; DB engellemez, K33 (2)) |
| Aynı egzersiz başlığı (9) | Açıklaması olan satır, sonra kaynakta önceki satır; `exercise_name` UNIQUE |
| Boş `Desc` / `Equipment` = `None` | NULL |
| `Member_ID n` | `user_n` üyesi (sayısal eşleme); `Phone_Number` → `users.phone` |
| `Join_Date` boş ya da geçmiş zincirle çakışıyor | O dönem atlanır |

Atlanan satırlar nedene göre sayılır ve komut çıktısında yalnız sayılar yazılır (satır değeri, kişisel veri yazılmaz).

**Abonelik ve check-in geçmişi (K31 (3), K33 (4); iş kuralları değişmedi).** Her üye için `sign_up_date`'ten son ziyarete kadar planın süresiyle bitişik `Expired` dönemler ve her dönem için bir `Membership` ödemesi doğrudan eklenir (Trigger 4 `Pending` olmayana dokunmaz); bugünü kapsayan geçmiş dönem üretilmez. `Join_Date` dönemi zincirden sonra başlıyorsa ayrıca eklenir. `Churn = No` üyelere bugünü kapsayan güncel dönem `Pending` eklenir ve ödemesiyle Trigger 4 onu `Active` yapar. Geçmiş check-in'ler Trigger 3 aynı transaction'da kapatılarak yüklenir; durum, Trigger 3'ün kuralının **ziyaret günü** için verdiği sonuçtur (seed'de Frozen/Cancelled yok: dönem içinde `Approved`, sonrasında `Rejected_Expired`, öncesinde `Rejected_No_Sub`). Yeni check-in satırlarının ertelenmiş FK denetimleri `SET CONSTRAINTS ALL IMMEDIATE` ile çalıştırılır (ALTER TABLE bekleyen tetik olaylarıyla çalışmaz), sonra `DEFERRED`'a dönülür (şemadaki tüm ertelenebilir kısıtlar INITIALLY DEFERRED); ardından trigger açılır. Hata olursa her şey, trigger kapatma dahil, geri alınır.

**Komut ve güvenlik.** `manage.py seed_kaggle_data --data-dir data/kaggle --database-name <ad>`: `--database-name` yapılandırılmış DB adıyla aynı değilse komut çalışmaz; boş olmayan DB'de (plan, salon, egzersiz ya da üye varsa) reddeder. Parola `SEED_USER_PASSWORD` ortam değişkeninden (yalnız dev); boşsa tüm parolalar kullanılamaz. Yazmalar 5000'lik `bulk_create` gruplarıyla (gerçek veride ~31 sn, 121 `query_logs` satırı; yalnız şablon). Personel (1 Owner, 1 Manager, 2 Receptionist, 6 Trainer), uzmanlıklar, şablon programlar, set bazlı loglar (`Favorite_Exercise` başlıkta anahtar sözcükle eşlenir, ağırlık `Total_Weight_Lifted_kg`'dan türetilir), son 4 hafta + gelecek 2 hafta dersler ve geçmiş derslerin Attended/No_Show rezervasyonları, 3 duyuru kural tabanlıdır.

## Kural tabanlı (deterministik, `random.seed` sabit) üretilen alanlar
`users.first_name`/`last_name` (üretilmiş Türkçe adlar, yukarıda), `users.email` (`<ad>.<soyad>.<id>@example.test`; Türkçe harfler ASCII'ye çevrilir: `gokce.cinar.7@example.test`), `password_hash` (tek, bilinen bir geliştirme parolasının PBKDF2 hash'i; yalnızca dev ortamı), `role_id`, `membership_plans.duration_days` ve `max_classes_per_week`, `rooms_facilities.max_capacity` ve `floor_zone`, `attendance_checkins.access_method` ve `checkin_status`, `program_exercises` hedefleri, set bazlı `member_workout_logs`. `roles`, `trainer_specializations`, `class_schedules`, `class_bookings`, `payments_and_pos`, `announcements` ve `query_logs` tamamen kural tabanlı üretilir.

## Kurallar
- Kaynakta bulunmayan bir alan "Kaggle'dan geldi" diye **gösterilmez** (NFR-05).
- Komut: `manage.py seed_kaggle_data --data-dir <yol>`. CSV'ler repoya girmez (`.gitignore`). Komut `audit_cli_execution()` içinde ve `audited_atomic()` ile çalışır.
- Yalnızca dev ve test DB'lerinde çalışır; gerçek DB'de çalıştırmak için ayrıca onay gerekir.
