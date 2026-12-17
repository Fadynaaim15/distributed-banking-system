# Member 3 – Banking App (FastAPI + psycopg3)

ده الجزء بتاع **Member 3** في مشروع Distributed Banking System: تطبيق البنك نفسه، اللي بياخد requests من العميل وينفّذ العمليات على CockroachDB.

العمليات المطلوبة: فتح حساب، استعلام عن الرصيد، تحويل، تاريخ التحويلات.

## الملفات اللي اتضافت

| الملف | إيه اللي جواه |
|---|---|
| `app/main.py` | الـ FastAPI app والـ 4 endpoints + `/health` |
| `app/db.py` | الـ connection pool، الـ transactions، الـ retry، والـ failover |
| `app/schemas.py` | الـ Pydantic models (validation للـ request والـ response) |
| `app/requirements.txt` | المكتبات المطلوبة |
| `app/.env.example` | قائمة الـ environment variables |
| `postman/Distributed-Banking-System.postman_collection.json` | Collection فيه request لكل operation |
| `database/schema.postgres.sql` | نسخة من الـ schema للتشغيل على PostgreSQL محلي بس |
| `docs/contributions/josam-tawadros.md` | وصف المساهمة (زي ملف Member 1) |

## المتطلبات

- Python 3.10 أو أحدث
- CockroachDB v23.1 شغال (الـ cluster بتاع الفريق)، أو PostgreSQL 13+ لو هتشتغل محلي
- Postman (للتجربة اليدوية)

## التشغيل

**1) الداتابيز.** الـ schema موجودة أصلاً من Member 1، متغيرتهاش:

```bash
cockroach sql --insecure --host=localhost:26257 -e "CREATE DATABASE IF NOT EXISTS banking;"
cockroach sql --insecure --host=localhost:26257 -d banking --file=database/schema.sql
```

لو بتشتغل على PostgreSQL محلي بدل الـ cluster (الـ `STRING` في Cockroach مش موجودة في Postgres، عشان كده فيه ملف تاني):

```bash
createdb banking
psql -d banking -f database/schema.postgres.sql
```

**2) المكتبات** (من root الـ repo):

```bash
pip install -r app/requirements.txt
```

**3) الـ connection string:**

```bash
# Linux / macOS
export DATABASE_URL="postgresql://root@localhost:26257/banking?sslmode=disable"

# Windows PowerShell
$env:DATABASE_URL = "postgresql://root@localhost:26257/banking?sslmode=disable"
```

لو الـ cluster فيه أكتر من نود، حطهم كلهم بالترتيب والـ driver بيعدّي للنود اللي بعده لو اللي قبله وقع:

```bash
export DATABASE_URL="postgresql://root@node1:26257,node2:26257,node3:26257/banking?sslmode=disable"
```

**4) التشغيل** (من root الـ repo، عشان `app.main:app` يتلاقى):

```bash
uvicorn app.main:app --reload
```

افتح `http://127.0.0.1:8000/docs` وهتلاقي Swagger فيه كل الـ endpoints جاهزة للتجربة.

## الـ Endpoints

| Method | Path | بيعمل إيه | الـ status |
|---|---|---|---|
| `GET` | `/health` | liveness + محاولة اتصال حقيقية بالداتابيز | 200 / 503 |
| `POST` | `/accounts` | فتح حساب | 201 |
| `GET` | `/accounts/{account_id}/balance` | الرصيد الحالي | 200 / 404 |
| `POST` | `/transfers` | تحويل بين حسابين | 201 جديد، 200 لو نفس الـ idempotency_key، 404، 409، 422 |
| `GET` | `/accounts/{account_id}/transfers` | تاريخ التحويلات (اللي بعتها واللي استلمها) | 200 / 404 |

### 1) فتح حساب

```bash
curl -X POST http://127.0.0.1:8000/accounts \
  -H "Content-Type: application/json" \
  -d '{"owner_name": "Josam Tawadros", "initial_balance": "1000.00"}'
```

```json
{
  "account_id": "8dd5997e-d83a-4b4a-b9ab-ea871bbba263",
  "owner_name": "Josam Tawadros",
  "balance": "1000.00",
  "created_at": "2026-12-15T03:08:48.923199+02:00"
}
```

`initial_balance` اختياري، لو مبعوتش بياخد الـ default بتاع الـ schema (0.00).

### 2) استعلام عن الرصيد

```bash
curl http://127.0.0.1:8000/accounts/8dd5997e-d83a-4b4a-b9ab-ea871bbba263/balance
```

بيرجّع نفس شكل الحساب فوق. لو الحساب مش موجود: `404` مع رسالة فيها الـ id.

### 3) تحويل

```bash
curl -X POST http://127.0.0.1:8000/transfers \
  -H "Content-Type: application/json" \
  -d '{
        "from_account_id": "8dd5997e-d83a-4b4a-b9ab-ea871bbba263",
        "to_account_id": "5fad50d1-ad6a-4ea3-87c1-100ed76a5ab9",
        "amount": "250.00",
        "idempotency_key": "9a81dcbf-552d-41c8-8af1-d7be5b066826"
      }'
```

```json
{
  "transfer_id": "148cea6d-5ed0-4d9a-885f-1955dfec89a9",
  "idempotency_key": "9a81dcbf-552d-41c8-8af1-d7be5b066826",
  "from_account_id": "8dd5997e-d83a-4b4a-b9ab-ea871bbba263",
  "to_account_id": "5fad50d1-ad6a-4ea3-87c1-100ed76a5ab9",
  "amount": "250.00",
  "created_at": "2026-12-15T03:08:48.935951+02:00",
  "replayed": false
}
```

لو بعتت نفس الـ `idempotency_key` تاني، بيرجع **نفس** الـ transfer بـ `replayed: true` و `200` بدل `201`، ومفيش فلوس بتتحرك تاني. لو الـ `idempotency_key` مش مبعوت، السيرفر بيولّد واحد.

الرصيد مش كفاية → `409` ومعاها `available_balance`. حساب مش موجود → `404`. نفس الحساب في الاتجاهين، أو مبلغ سالب، أو أكتر من رقمين عشريين → `422`.

### 4) تاريخ التحويلات

```bash
curl "http://127.0.0.1:8000/accounts/8dd5997e-d83a-4b4a-b9ab-ea871bbba263/transfers?limit=50&offset=0"
```

```json
{
  "account_id": "8dd5997e-d83a-4b4a-b9ab-ea871bbba263",
  "count": 1,
  "limit": 50,
  "offset": 0,
  "transfers": [
    {
      "direction": "sent",
      "transfer_id": "148cea6d-5ed0-4d9a-885f-1955dfec89a9",
      "idempotency_key": "9a81dcbf-552d-41c8-8af1-d7be5b066826",
      "counterparty_account_id": "5fad50d1-ad6a-4ea3-87c1-100ed76a5ab9",
      "amount": "250.00",
      "created_at": "2026-12-15T03:08:48.935951+02:00"
    }
  ]
}
```

الترتيب من الأحدث للأقدم، و `direction` بتقول التحويل طالع (`sent`) ولا داخل (`received`). الـ pagination بـ `limit` (1–200، الافتراضي 50) و `offset`.

## إزاي تجربها بـ Postman

1. اعمل Import للملف `postman/Distributed-Banking-System.postman_collection.json`.
2. شغّل الـ requests بالترتيب من 0 لـ 9. كل request بيحفظ الـ ids اللي اللي بعده محتاجها في collection variables، فمش هتنسخ حاجة بإيدك.
3. الـ request رقم 4 بيولّد `idempotency_key` جديد كل مرة، ورقم 5 بيبعته تاني عشان تشوف الـ replay.

## ليه psycopg3 بالطريقة دي

- **`%s` placeholders في كل query.** مفيش أي string concatenation، فالـ SQL injection مقفول.
- **`Decimal` مش `float`.** المبالغ بتوصل من الـ JSON كـ `Decimal`، وبتتحوّل لـ `numeric` في الداتابيز، وبتخرج كـ string بـ رقمين عشريين. لو استخدمنا `float` كان `0.1 + 0.2` هيبقى مشكلة حقيقية في الأرصدة.
- **`AsyncConnectionPool`.** الاتصالات بتتفتح مرة وتتعاد، ومش بنفتح connection لكل request. ده اللي هيستحمل الـ load testing بعدنا.
- **التحويل كله في transaction واحدة.** الـ insert في `transfers` والـ debit والـ credit مع بعض: يا كلهم يتحققوا يا ولا واحد فيهم. لو النود وقعت في النص، الـ transaction مش بتتكمل والفلوس ما بتتحركش.
- **`SELECT … ORDER BY account_id FOR UPDATE`** بيقفل الحسابين بترتيب ثابت، فتحويلين في اتجاهين متعاكسين مش بيعملوا deadlock على بعض.
- **`idempotency_key` بـ unique constraint في الداتابيز،** مش check في الكود. لو العميل بعت نفس التحويل مرتين (retry بعد timeout مثلاً) أو الاتنين وصلوا في نفس اللحظة، الداتابيز نفسها بتمنع التحويل التاني، والتطبيق بيرجّع التحويل الأصلي.
- **Retry على الأخطاء القابلة للتكرار:** `40001` (serialization_failure)، `40P01` (deadlock)، وأخطاء الاتصال. CockroachDB بترجع `40001` كتير تحت الـ concurrency، والـ retry بيعيد الـ transaction كاملة بـ backoff.
- **Multi-host في الـ connection string.** لو أول نود وقع، الـ driver بيكمل على اللي بعده من غير ما الكود يتغير. ولو الداتابيز كلها وقعت، التطبيق بيفضل شغال وبيرجّع `503` من `/health` وبيرجع لوحده أول ما الداتابيز ترجع.

## ليه FastAPI بالطريقة دي

- **Pydantic على كل request.** المبلغ السالب، الـ UUID الغلط، التحويل لنفس الحساب، وأكتر من رقمين عشريين كلهم بيتمسكوا قبل ما يوصلوا للداتابيز ويرجعوا `422` مفهوم بدل `500`.
- **`async def` مع pool غير متزامن.** مفيش thread محجوز مستني الداتابيز، فالسيرفر بياخد requests أكتر في نفس الوقت.
- **Exception handlers** للـ `AccountNotFound` (404) و `InsufficientFunds` (409) و `PoolTimeout`/`OperationalError` (503)، عشان شكل الـ error يبقى ثابت في كل الـ endpoints.
- **`201` للجديد و `200` للـ replay.** العميل يعرف من الـ status لو التحويل اتعمل دلوقتي ولا كان موجود قبلاً.

## ملاحظات وحدود

- مفيش authentication/authorization، لأنها مش في التكليف بتاع الجزء ده. أي حد عنده الـ URL يقدر ينادي الـ endpoints.
- الـ schema بتاعة Member 1 زي ما هي، ومفيش أي تعديل عليها. `database/schema.postgres.sql` نسخة محلية للـ testing بس.
- المبالغ بترجع string مش number، وده مقصود (شوف فوق).
- الـ `/health` مش بيعمل أي كتابة في الداتابيز، مجرد `SELECT 1`.

## أسئلة متوقعة في المناقشة

**لو نفس التحويل اتبعت مرتين؟** الـ `idempotency_key` عليه unique constraint في الداتابيز. أول request بيعمل التحويل، والتاني بيقرأ التحويل الموجود ويرجّعه بـ `replayed: true` و `200`. مفيش فلوس بتتحرك مرتين.

**لو الاتنين وصلوا في نفس اللحظة بنفس الـ key؟** واحد بس فيهم اللي الـ insert بتاعه ينجح، والتاني بياخد `UniqueViolation`، فالتطبيق بيقرأ التحويل الأصلي ويرجّعه.

**إزاي الرصيد مش بيبقى سالب؟** الحسابين مقفولين بـ `FOR UPDATE` جوه الـ transaction، والرصيد بيتقرأ بعد القفل، ولو مش كفاية بنرجّع `409` قبل أي تعديل. وكمان فيه `CHECK (balance >= 0)` في الـ schema كخط دفاع تاني.

**لو النود وقعت في نص التحويل؟** الـ transaction مش بتتكمل، فمفيش debit من غير credit. التطبيق بيعيد المحاولة على نود تانية (multi-host DSN)، ولو الداتابيز رجعت بعد ثانية بيرجع لوحده.

**إزاي ضمنت إن الـ transfer record والرصيد متطابقين؟** التلاتة (insert + debit + credit) في نفس الـ transaction، فمستحيل واحد يتكتب والتاني لا.

## التحقق اللي اتعمل قبل التسليم

- كل الـ endpoints اترد عليها فعلياً على PostgreSQL 16 شغال، والـ schema اتعملت من `database/schema.postgres.sql`.
- 2 accounts، مجموع الأرصدة `1000.00` قبل وبعد، 22 transfer مجموعهم `455.00`، والرصيد النهائي مطابق للحساب اليدوي.
- 20 تحويل متوازي بـ `10.00`: 20 صف في `transfers`، مفيش رصيد سالب، والمجموع الكلي ثابت.
- 10 requests متوازية بنفس الـ `idempotency_key`: transfer واحد بس، والـ 10 كلهم رجعوا نفس الـ `transfer_id`.
- Failover: أول host في الـ DSN مش موجود → التطبيق اشتغل على التاني.
- الداتابيز وقعت والتطبيق شغال → `/health` رجّع `503`، وأول ما رجعت اشتغل تاني من غير restart.

## إضافة Member 5 (failure testing)

الـendpoints الأربعة زي ما هي. اللي اتضاف:

| الحاجة | إيه هي |
|---|---|
| `GET /cluster` | بيقول التطبيق دلوقتي متكلم مع أنهي node، وحالة الـ3 nodes، وعداد الـretries (كل retry وسببه) وحالة الـpool. ده اللي بيخلّي الـfailover رقم ظاهر مش إحساس |
| `connect_timeout` في الـDSN | النود اللي مش بترد بتتساب بعد 5 ثواني بدل ما الطلب يستنى دقيقة ويرجع 503 |
| `DB_FAILOVER_BUDGET` | الاتصال المقطوع بيتعاد لمدة 20 ثانية (مش عدد محاولات ثابت)، لأن وقت وقوع نود المطلوب إننا نستنى الـpool يلاقي نود تانية |
| `DB_POOL_CHECK` | لو =1 بيختبر الـconnection قبل ما يسلمها (بيكلّف round trip زيادة لكل request) |

الـDSN في اختبار الفشل لازم يكون التلات نودز مباشرة، مش HAProxy:

```bash
export DATABASE_URL="postgresql://root@localhost:26258,localhost:26259,localhost:26260/bank?sslmode=disable"
```

السكريبتات والـrunbook: [`load-testing/README.md`](../load-testing/README.md) و
[`docs/member5-failure-testing-runbook.md`](../docs/member5-failure-testing-runbook.md).
