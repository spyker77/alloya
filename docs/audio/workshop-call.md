# A workshop call with one assistant or a team

| Setup | Live call in Russian | English dub |
| --- | --- | --- |
| Three assistants | [Team original (2:12)](workshop-call.mp3?raw=true) | [Team dub (2:16)](workshop-team-english-dub.mp3?raw=true) |
| One assistant | [Solo original (2:02)](workshop-solo.mp3?raw=true) | [Solo dub (2:04)](workshop-solo-english-dub.mp3?raw=true) |

For the Russian calls, we played a synthetic caller’s lines (ElevenLabs v4, Nelli voice) through the dashboard’s browser audio connection in an isolated workspace. Yandex SpeechKit recognized the caller, DeepSeek generated the assistants’ replies and Yandex LiveTTS spoke them. The recordings preserve what the caller heard, including the pauses. All voices and order data are synthetic.

ElevenLabs later voiced both sides of each English dub from the translated transcript. The timestamps and action receipts below belong to the original Russian calls.

## English listening guide

A fleet manager wants to bring two vehicles to a repair shop on Saturday. Sofia handles the entire solo call. In the team recording, Denis handles prices and Vera handles pickup and callbacks.

| Team | Solo | What you hear |
| --- | --- | --- |
| 0:28 | 0:28 | Two vehicles cost 2,400 ₽ to diagnose. In the team call, Denis introduces himself before quoting. |
| 0:46 | 0:45 | A colleague is bringing a third car. The assistant revises the total to 3,600 ₽. |
| 1:05 | 1:01 | Order 42 is ready. The driver needs the order number and an SMS code at pickup. The status came from a read-only lookup in the test CRM. |
| 1:35 | 1:27 | The caller changes tomorrow’s callback from 10:00 to 11:00. The assistant reads back the new time and waits for confirmation. Each browser call produced one simulated booking for 11:00. |

## Transcript

### 0:00 · Opening hours

**0:00 · София** Автомастерская, здравствуйте! Я София. Чем могу помочь?

**0:05 · Клиент** Здравствуйте! У меня небольшой автопарк. Если я в субботу после обеда подъеду, вы до скольких работаете?

**0:15 · София** В субботу мастерская открыта до шестнадцати часов.

### 0:18 · Two diagnostics become three

**0:18 · Клиент** София, а кто по ценам подскажет? Хочу пригнать на диагностику две машины. Во сколько мне это обойдётся?

**0:28 · Денис** С вами Денис. Диагностика стоит 1200 рублей за машину, за две машины выйдет 2400 рублей.

**0:35 · Клиент** А, подождите… Коллега тоже поедет. Тогда три машины. Сколько это вместе?

**0:46 · Денис** За три машины диагностика выйдет 3600 рублей.

### 0:50 · Picking up order 42

**0:50 · Клиент** Поняла. А с кем можно поговорить по выдаче? Мы у вас фургон оставляли, заказ номер сорок два. Его уже можно забрать?

**1:05 · Вера** С вами Вера. Заказ 42 готов к выдаче. Для получения водителю нужны номер заказа и код из СМС мастерской, код показывают лично на стойке выдачи.

### 1:17 · Moving the callback

**1:17 · Клиент** Поняла, водитель покажет код на месте. Вера, перезвоните мне, пожалуйста, завтра в десять утра на этот номер.

**1:28 · Вера** Перезвонить 29 ноября в 10:00 на номер, с которого звоните, всё верно?

**1:35 · Клиент** Ой, в десять я за рулём. Перезвоните на этот же номер в одиннадцать утра, пожалуйста.

**1:44 · Вера** Перезвонить 29 ноября в 11:00 на номер, с которого звоните, всё верно?

**1:50 · Клиент** Да, всё верно. Завтра в одиннадцать, на этот номер.

**1:58 · Вера** Готово, перезвоним вам завтра в 11:00.

**2:02 · Клиент** Спасибо, теперь всё понятно. До свидания!

**2:09 · Вера** До свидания!

## What the application verified

Вера used her workspace’s read-only order tool. The test CRM returned «Готов к выдаче» for order 42. The caller heard the pickup status on that turn. The callback flow read back 10:00 and then the corrected 11:00. The browser emitted one simulated scheduling receipt for 11:00 after the caller agreed. No outbound call was scheduled.

[Team handoffs and caller actions](../voice.md#teams-and-caller-actions) · [Browser audio and playback](../../backend/tests/manual/_caller_bridge.py)

## Single-assistant recording

София handles the workshop’s prices, order lookup and callback in one voice. The synthetic caller uses the same recorded quantity correction as in the team call. The recording keeps the actual pauses.

**0:00 · София** Автомастерская, здравствуйте! Я София. Чем могу помочь?

**0:05 · Клиент** Здравствуйте! У меня небольшой автопарк. Если я в субботу после обеда подъеду, вы до скольких работаете?

**0:15 · София** В субботу мастерская открыта до шестнадцати часов.

**0:18 · Клиент** София, а кто по ценам подскажет? Хочу пригнать на диагностику две машины. Во сколько мне это обойдётся?

**0:28 · София** Диагностика стоит 1200 рублей за машину, за две машины выйдет 2400 рублей.

**0:34 · Клиент** А, подождите… Коллега тоже поедет. Тогда три машины. Сколько это вместе?

**0:45 · София** За три машины диагностика выйдет 3600 рублей.

**0:48 · Клиент** Поняла. А с кем можно поговорить по выдаче? Мы у вас фургон оставляли, заказ номер сорок два. Его уже можно забрать?

**1:01 · София** Заказ 42 готов к выдаче. Для получения водителю нужны номер заказа и код из СМС мастерской, код он показывает лично на стойке выдачи.

**1:11 · Клиент** Поняла, водитель покажет код на месте. Перезвоните мне, пожалуйста, завтра в десять утра на этот номер.

**1:21 · София** Перезвонить 29 ноября в 10:00 на номер, с которого звоните, всё верно?

**1:27 · Клиент** Ой, в десять я за рулём. Перезвоните на этот же номер в одиннадцать утра, пожалуйста.

**1:36 · София** Перезвонить 29 ноября в 11:00 на номер, с которого звоните, всё верно?

**1:42 · Клиент** Да, всё верно. Завтра в одиннадцать, на этот номер.

**1:48 · София** Готово, перезвоним вам завтра в 11:00.

**1:52 · Клиент** Спасибо, теперь всё понятно. До свидания!

**1:59 · София** До свидания!

София used the read-only CRM tool for order 42. The browser emitted one simulated callback receipt for 11:00 after the caller confirmed the revised time. No outbound call was scheduled.
