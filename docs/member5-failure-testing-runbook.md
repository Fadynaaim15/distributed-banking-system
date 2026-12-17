# Member 5 — Failure Testing: Runbook للفيديو

الهدف من الفيديو: تثبت إن التطبيق **بيكمل شغال** لما واحدة من الـ3 machines بتاعت
CockroachDB تقع، وإنه **بيرجع لوحده** لما ترجع. مفيش كود بيتكتب قدام الكاميرا — إنت
بتشغّل اللي جاهز وبتقرأ الأرقام.

مدة الفيديو المستهدفة: **3–5 دقايق**، take واحد من غير قطع.

---

## 1. قبل التسجيل (مرة واحدة)

### 1.1 الكلاستر

Docker Desktop لازم يكون شغال.

```powershell
cd infrastructure\docker
docker compose up -d
docker compose logs db-init        # استنى لحد ما تشوف: [init] done
docker compose ps                  # roach1, roach2, roach3, haproxy = Up
```

الـ`db-init` بيقفل بعد ما يخلص، وده طبيعي.

لو عايز أرقام نضيفة قبل التسجيل (اختياري، بياخد 2–3 دقايق):

```powershell
docker compose down -v
docker compose up -d
docker compose logs -f db-init
```

### 1.2 التطبيق

```powershell
# من root الـ repo
pip install -r app\requirements.txt

$env:DATABASE_URL = "postgresql://root@localhost:26258,localhost:26259,localhost:26260/bank?sslmode=disable"
uvicorn app.main:app
```

**مهم جدًا:** الـDSN فوق فيه **التلات نودز بالترتيب** على الـports اللي الـcompose
بيطلعها (26258 = roach1، 26259 = roach2، 26260 = roach3).

**متحطّش** `localhost:26257` (ده HAProxy). لو التطبيق بيكلم HAProxy، الـfailover بيحصل
جوه HAProxy مش في التطبيق، والـdemo بيبقى مش بيثبت حاجة.

### 1.3 تأكيد إن كل حاجة تمام قبل ما تسجّل

```powershell
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/cluster
```

لازم تشوف:

```json
{"serving_node": {"node_id": 1}, "cluster": {"live_nodes": 3, "total_nodes": 3, "quorum": true}}
```

والداشبورد: <http://localhost:8080> بيفتح ويوري 3 nodes.

### 1.4 الأرقام اللي هتقارن بيها

```powershell
docker exec roach2 ./cockroach sql --insecure -d bank -e "SELECT count(*), sum(balance) FROM accounts;"
```

المتوقع: `1000` حساب و`10000000.00`. سجّل الرقم ده على ورقة أو في التعليق —
هتقارنه في آخر الفيديو بعد آلاف التحويلات، ولازم يفضل **نفس الرقم** (التحويل بين
حسابين مش بيغيّر المجموع).

---

## 2. ترتيب الشاشة (5 نوافذ)

| # | إيه اللي فيها | ليه |
|---|---|---|
| T1 | `uvicorn app.main:app` | التطبيق |
| T2 | `python load-testing/continuous_transfers.py --duration 300` | الـtraffic والأرقام |
| T3 | `python load-testing/node_failure.py ...` | إيقاف وتشغيل النود |
| T4 | `cockroach sql` (اختياري) | `SELECT sum(balance)` قدام الكاميرا |
| B | Chrome: `localhost:8080` | الـdashboard |

كل أوامر `node_failure.py` بتفترض إن التطبيق على `http://127.0.0.1:8000`؛ لو شغّالته
على port تاني زوّد `--app-url http://127.0.0.1:PORT`.

T1 وT3 مش بيتكتب فيهم حاجة غير أول أمر. اللي بيتحرك قدام الكاميرا هو T2 (الأرقام
بتزيد) وT3 (بتوقف وبتشغّل) وB (النود بتموت وبترجع).

---

## 3. سيناريو التسجيل بالثانية

### 0:00 – 0:25 — التعريف

**قول:** "ده الـ3-node CockroachDB cluster بتاع المشروع. التطبيق بيتكلم مع التلات
نودز مباشرة من غير load balancer، وعشان كده هو نفسه المسؤول إنه يلاقي نود شغالة.
هقتل واحدة منهم دلوقتي وسط الـtraffic وأوريكم إن مفيش request واحد فشل."

**ورّي:** `curl http://127.0.0.1:8000/cluster` → 3 live، `serving_node: 1`.

### 0:25 – 0:50 — نود واحدة على الأقل تقع، والتطبيق يفضل شغال

في T2:

```powershell
python load-testing/continuous_transfers.py --duration 300
```

**قول:** "السكريبت ده بيعمل transfers حقيقية من 8 clients بالتوازي. كل سطر بيطلع كل
ثانية: عدد الناجح، عدد الفاشل، والـnode اللي التطبيق بيتكلم معاها دلوقتي."

**ورّي:** السطر بيكبر، `FAIL=0`، و`node=1`.

### 0:50 – 1:10 — الداشبورد قبل الحادثة

**قول:** "من CockroachDB dashboard: تلات نودز، كلهم live، والـranges متوزعة عليهم
تلاتتهم. الـSQL Activity بيوري التطبيق باسم `banking-app` وده الاسم اللي التطبيق
بيبعت بيه نفسه."

**ورّي:** Overview → Node List (3 خضراء)، وSQL Activity → Statements.

### 1:10 – 1:25 — إعلان اللي هتعمله

**قول:** "هوقف roach1 — النود اللي التطبيق شغال عليها دلوقتي — لمدة 30 ثانية. النودز
التانية الاتنين لسه أغلبية، فالكلستر هيفضل يقرا ويكتب. اللي هيتغير إن التطبيق لازم
يلاقي نود تانية لوحده، من غير ما حد يعيد تشغيله."

### 1:25 – 1:45 — الأوامر

في T3:

```powershell
python load-testing/node_failure.py status
python load-testing/node_failure.py stop roach1
```

**قول وانت بتنفّذ:** "بوقفها بـ`docker compose stop`، مش `kill`، لأن الـrestart
policy في الـcompose هترجّعها فورًا لو استخدمت kill."

### 1:45 – 2:20 — أهم 35 ثانية في الفيديو

**ورّي التلاتة دول بالترتيب:**

1. **T2:** `node=1` بقى `node=2`، والـ`live=2`، و`FAIL=` لسه **صفر**، والأرقام
   بتزيد. (ممكن يحصل وقفة 3–4 ثواني في العدّ لحظة القتل — عادي، الأهم إن الـFAIL
   بيفضل صفر وإن العدّ رجع يكمل.)
2. **T3:**
   ```powershell
   python load-testing/node_failure.py status
   ```
   node 1 = DOWN، والباقي live.
3. **B:** الـdashboard بيوري node 1 dead / suspect.

**قول:** "التطبيق كان فاتح 10 connections موزعين. اللي كانوا على roach1 اتقطعوا،
والـretry في `app/db.py` عاد المحاولة على نود تانية — والـidempotency_key في
الداتابيز ضمن إن التحويل اللي كان في النص مايتعملش مرتين. عدد الـfailover retries
بيبان في `/cluster`."

```powershell
curl http://127.0.0.1:8000/cluster
```

**ورّي:** `live_nodes: 2`, `quorum: true`, و`retries.failover` رقم أكبر من صفر
(في الاختبار بتاعنا كان **9** — عدد الـconnections اللي كانت على النود اللي وقعت).

### 2:20 – 2:45 — رجّع النود

في T3:

```powershell
python load-testing/node_failure.py start roach1 --wait-rejoin 180
```

**قول:** "بشغّلها تاني. السكريبت بيستنى لحد ما ترجع تظهر live في الكلاستر، مش بس
لحد ما الـcontainer يقوم."

**ورّي:** `live=3/3` و`roach1 rejoined the cluster after Xs`، والـdashboard رجع أخضر.

### 2:45 – 3:10 — الأرقام النهائية

في T4 (السكريبت بيفتح 10 حسابات جديدة بـ100,000 كل واحد، فالرقم الخام هيزيد مليون —
المهم الـseed total):

```powershell
docker exec roach2 ./cockroach sql --insecure -d bank -e "SELECT count(*) AS accounts, sum(balance) AS total, sum(balance) - (count(*) - 1000) * 100000.00 AS seed_total FROM accounts;"
```

**قول:** "الـ`seed_total` لازم يكون 10,000,000.00 بالظبط زي قبل ما أبدأ. يعني آلاف
التحويلات غيّرت أرصدة الحسابات بس ماضيّعتش ولا أنشأت مليم. ومفيش request واحد رجع
error للعميل."

(لو شغّلت `pytest` على نفس الكلاستر قبل التسجيل، فيه حسابات زيادة من الـtests وهتخرب
المعادلة دي — أعمل `docker compose down -v` و`up -d` قبل التسجيل، أو تجاهل السطر
ده واكتفي بـ`FAIL=0`.)

**ورّي:** آخر سطر في T2: `RESULT ok=... FAILED=0` و`serving node changes: [('1','2',...)]`.

### 3:10 – 3:20 — الإغلاق

**قول:** "يعني: عقدة وقعت وسط الـtraffic، التطبيق كمّل من غير ما يفشل request،
والعقدة رجعت وانضمّت للكلاستر لوحدها."

**اقفل الـtraffic بـ`Ctrl+C`** (لو لسه شغال) عشان الفيديو يبان مقصود.

---

## 4. إيه اللي بيثبت إن التطبيق فعلاً كمّل شغال

متحكيش "شغال" — قول الأرقام دي:

| الدليل | مكانه | القيمة المتوقعة |
|---|---|---|
| عدد الـrequests الفاشلة | T2: `FAIL=` | **0** طول الوقت |
| العدّ ما وقفش | T2: العدد بيرتفع قبل/أثناء/بعد | بيرتفع |
| التطبيق انتقل لنود تانية | T2: `node=` / `GET /cluster` → `serving_node` | من 1 لـ2 |
| الكلاستر لسه عندها أغلبية | `GET /cluster` → `live_nodes` و`quorum` | 2/3 و`true` |
| الـfailover اشتغل | `GET /cluster` → `retries.failover` | أكبر من 0 (9 عندنا) |
| الرصيد الكلي ثابت | `SELECT sum(balance)` | 10000000.00 قبل وبعد |
| النود رجعت | `node_failure.py status` | 3/3 live |

---

## 5. الداشبورد: إيه اللي تفتحه بالظبط

- **Overview → Node List**: التلات نودز. بعد القتل roach1 بيبقى dead/suspect خلال
  10–15 ثانية (الـliveness محتاجة وقت، فمتستعجلش).
- **SQL Activity → Statements**: بيبان الـ`banking-app` كتطبيق، والـstatements
  (`INSERT INTO transfers`, `UPDATE accounts`) وعددهم بيزيد.
- **Databases → bank → accounts**: عدد الصفوف (1000 + الحسابات اللي السكريبت فتحها).

لو الداشبورد بطيء في التسجيل، افتح التاب قبل ما تبدأ التسجيل وسيبه محمّل.

---

## 6. شكل الـtake الكويس

- شاشة واحدة، مفيش قطع، مفيش تحريك نوافذ.
- بتقول اللي هتعمله **قبل** ما تعمله، وبعدها بتوري النتيجة.
- الأرقام بتزيد على الشاشة قبل وأثناء وبعد الحادثة.
- بتشاور على رقم معيّن (FAIL=0، failover retries=9، live 2/3) مش بتقول "شغال تمام".
- بتذكر إن التطبيق بيعيد المحاولة والـidempotency_key بتمنع التحويل المكرر —
  دي أهم نقطة تقنية في الـdemo.
- 3–5 دقايق كفاية. متطوّلش.

---

## 7. أخطاء شائعة بتخرب الديمو

1. **التطبيق متوصّل بـHAProxy (26257).** مفيش failover هيبان، والـdemo مش بيثبت
   حاجة عن التطبيق. لازم الـDSN فيه 26258,26259,26260.
2. **قتل نود مش اللي التطبيق عليها.** الـdriver بيفضل على أول host بيرد، فلو قتلت
   roach2 والتطبيق على roach1، مفيش حاجة هتحصل وهتبان كإن الـfailover مش شغال.
   اعرف النود الصح من `GET /cluster` → `serving_node`.
3. **`docker kill` بدل `docker compose stop`.** الـ`restart: unless-stopped` هيرجّع
   النود في ثواني وتبان كإنها ماماتتش.
4. **قتل نودين.** مفيش quorum، والتطبيق بيرجع `503` — سلوك صح، بس ده مش اللي
   بتثبته.
5. **البدء قبل ما الـseed يخلص.** `/cluster` هيرجع `total_nodes` أقل من 3.
6. **`docker compose down -v` بالغلط.** بيمسح الداتا كلها، وهتحتاج تعيد الـseed
   (بياخد دقايق).
7. **تقول "رجعت" بمجرد ما الـcontainer يقوم.** الصح إن `node_failure.py` يقول
   `rejoined` و`live=3/3`.
8. **تشغّل الـtraffic بعد القتل.** لازم يكون شغال **قبل** القتل وإلا مفيش traffic
   يتحوّل.
9. **تنسى تصوّر الأرقام النهائية.** آخر 20 ثانية هي الخلاصة.

---

## 8. لو حصلت مشكلة أثناء التسجيل

| المشكلة | الحل |
|---|---|
| `FAIL` ظهر مرة أو مرتين | لو النودز لسه أقل من الأغلبية (قتلت اتنين) أو الداتابيز لسه بترجع، استنى 10 ثواني وأعد التسجيل من عند الحركة |
| الـtraffic وقف | `Ctrl+C` وشغّله تاني بـ`--duration 300` |
| الداشبورد مش بيفتح على 8080 | جرّب 8081 أو 8082 (نفس الكلاستر) |
| النود مش راجعة | `docker compose start roach1` ثم `docker compose logs roach1 --tail 30` |
| الـapp بيرجع 503 | `docker compose ps` — لو أقل من نودين شغالين مفيش quorum، شغّل اللي وقفت |
| الداتا اتلخبطت وعايز تبدأ نضيف | `docker compose down -v` ثم `up -d` واستنى `db-init` |

---

## 9. بعد التسجيل

1. حط الفيديو في `evidence/failure-testing/` (اسم مقترح:
   `member5-failure-testing.mp4`). لو الملف كبير، ارفعه على Google Drive وحط
   اللينك في ملف نصي جنبه.
2. حط صورة من الـdashboard والنود ميتة، وصورة بعد ما رجعت.
3. حط ملف الـsummary اللي الـtraffic بيكتبه:
   `python load-testing/continuous_transfers.py --duration 300 --summary-file evidence/failure-testing/traffic-summary.json`
4. اكتب اللي حصل في `docs/contributions/josam-hany 5.md` (جاهز، عدّل الأرقام لو
   أرقامك مختلفة).
5. الـpush:

```powershell
git add app load-testing docs evidence
git commit -m "Member 5: failure testing - reconnect, traffic generator, drill and evidence"
git push
```
