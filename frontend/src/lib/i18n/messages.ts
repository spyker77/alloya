/**
 * Localized message catalogue (Russian).
 *
 * Hand-maintained replacement for the former Paraglide-generated module.
 * Every key is exported as a function so call sites can keep the `m.foo()`
 * shape without paraglide's compile step or runtime.
 *
 * Interpolated messages take a named-argument object (mirrors the prior API).
 * Russian plural forms use ``Intl.PluralRules`` via the ``plural`` helper.
 */

import { plural } from './plural';

export const aria_loading = (): string => 'Загрузка';
export const aria_navigating = (): string => 'Загрузка страницы';
export const aria_navigation = (): string => 'Основная навигация';
export const assistants_analytics_analyzed = (): string => 'звонков проанализировано';
export const assistants_analytics_avgcostpercall = (): string => 'Средняя стоимость звонка';
export const assistants_analytics_avgduration = (): string => 'Среднее время звонка';
export const assistants_analytics_callvolume = (): string => 'Количество звонков';
export const assistants_analytics_callvolumedesc = (): string => 'Количество звонков за выбранный период.';
export const assistants_analytics_completed = (): string => 'завершено';
export const assistants_analytics_costsummary = (): string => 'Расходы';
export const assistants_analytics_costsummarydesc = (): string => 'Использование и расходы по этому ассистенту.';
export const assistants_analytics_errors = (): string => 'ошибок';
export const assistants_analytics_mixed = (): string => 'Смешанный';
export const assistants_analytics_mostlypositive = (): string => 'В основном позитивный';
export const assistants_analytics_needsattention = (): string => 'Требует внимания';
export const assistants_analytics_nodata = (): string =>
	'Данных пока нет. Совершите несколько звонков с этим ассистентом, чтобы увидеть показатели эффективности.';
export const assistants_analytics_recentcalls = (): string => 'Последние звонки';
export const assistants_analytics_recentcallsdesc = (): string => 'Последние звонки, обработанные этим ассистентом.';
export const assistants_analytics_recentcallsempty = (): string => 'У этого ассистента пока нет звонков';
export const assistants_analytics_sentiment = (): string => 'Настроение';
export const assistants_analytics_title = (): string => 'Обзор эффективности';
export const assistants_analytics_titledesc = (): string => 'Ключевые показатели этого ассистента.';
export const assistants_avatar_remove = (): string => 'Удалить фото';
export const assistants_avatar_removed = (): string => 'Фото удалено.';
export const assistants_avatar_removefailed = (): string => 'Не удалось удалить фото.';
export const assistants_avatar_replace = (): string => 'Сменить фото';
export const assistants_avatar_toolarge = (): string => 'Файл слишком большой. Максимум — 2 МБ.';
export const assistants_avatar_unsupportedtype = (): string => 'Поддерживаются только PNG, JPEG и WebP.';
export const assistants_avatar_upload = (): string => 'Загрузить фото';
export const assistants_avatar_uploaded = (): string => 'Фото обновлено.';
export const assistants_avatar_uploadfailed = (): string => 'Не удалось загрузить фото.';
export const assistants_clone = (): string => 'Клонировать';
export const assistants_confirmdelete = (): string =>
	'Вы уверены, что хотите удалить этого ассистента? Это действие нельзя отменить.';
export const assistants_createassistant = (): string => 'Нанять';
export const assistants_createassistantsubtitle = (): string => 'Подключите нового ассистента.';
export const assistants_deleteassistant = (): string => 'Удалить ассистента';
export const assistants_deleteassistanttitle = (): string => 'Удалить ассистента';
export const assistants_detail_hired = (p: { date: string | number }): string => `На работе с ${p.date}`;
export const assistants_editassistant = (): string => 'Настроить ассистента';
export const assistants_editassistantdesc = (): string => 'Настройка профиля и поведения ассистента.';
export const assistants_features_callanalytics = (): string => 'Аналитика звонков';
export const assistants_features_callanalyticsdesc = (): string => 'Отслеживание показателей и транскрипций.';
export const assistants_features_customvoice = (): string => 'Выбор голоса';
export const assistants_features_customvoicedesc = (): string => 'Выбирайте из множества ИИ-голосов.';
export const assistants_features_smartconversations = (): string => 'Умные разговоры';
export const assistants_features_smartconversationsdesc = (): string => 'Естественный голосовой ИИ в реальном времени.';
export const assistants_filters_searchplaceholder = (): string => 'Поиск по имени...';
export const assistants_form_advancedoptions = (): string => 'Дополнительно';
export const assistants_form_advancedoptionsdesc = (): string =>
	'Тонкая настройка поведения и возможностей ассистента.';
export const assistants_form_autoretry = (): string => 'Автоперезвон';
export const assistants_form_autoretrydesc = (): string =>
	'Автоматически перезванивать, если абонент не ответил, занят или сработала голосовая почта.';
export const assistants_form_basicinfo = (): string => 'Об ассистенте';
export const assistants_form_basicinfodesc = (): string => 'Личность и характер ассистента.';
export const assistants_form_callbehavior = (): string => 'Стиль общения';
export const assistants_form_callbehaviordesc = (): string => 'Поведение во время звонка.';
export const assistants_form_consentmessagerequired = (): string =>
	'Введите сообщение о согласии на запись или отключите запись разговора.';
export const assistants_form_customtools = (): string => 'Дополнительные навыки';
export const assistants_form_customtoolshelp = (): string =>
	'Определите дополнительные навыки через HTTP-вебхук-серверы. Для каждого навыка нужны описание функции (function) и сервер с адресом вебхука.';
export const assistants_form_description = (): string => 'Описание';
export const assistants_form_descriptionplaceholder = (): string => 'Опишите, чем занимается этот ассистент...';
export const assistants_form_dtmftool = (): string => 'DTMF';
export const assistants_form_dtmftooldesc = (): string =>
	'Разрешить ассистенту отправлять тональные сигналы: 1–9, *, #';
export const assistants_form_enableautoretry = (): string => 'Включить автоперезвон';
export const assistants_form_enablerecording = (): string => 'Включить запись разговора';
export const assistants_form_enablevoicemaildetection = (): string => 'Включить определение голосовой почты';
export const assistants_form_firstmessage = (): string => 'Приветствие';
export const assistants_form_firstmessagedesc = (): string => 'Настройте приветственное сообщение.';
export const assistants_form_firstmessageplaceholder = (): string => 'Здравствуйте! Чем могу помочь?';
export const assistants_form_firstmessagerequired = (): string =>
	'Введите приветственное сообщение или отключите приветствие.';
export const assistants_form_formatjson = (): string => 'Форматировать JSON';
export const assistants_form_forwardnumber = (): string => 'Номер для переадресации';
export const assistants_form_forwardnumberhelp = (): string =>
	'Номер телефона, на который будут переводиться звонки, когда ассистенту нужно соединить звонящего с оператором.';
export const assistants_form_integrationsdesc = (): string =>
	'Выберите интеграции, к которым ассистент может обращаться во время звонка.';
export const assistants_form_integrationsmanage = (): string => 'Управлять интеграциями';
export const assistants_form_integrationsnone = (): string => 'Интеграции пока не подключены.';
export const assistants_form_integrationsrecommended = (): string => 'Рекомендуется';
export const assistants_form_integrationsuseall = (): string =>
	'Использовать все активные интеграции рабочего пространства';
export const assistants_form_maxduration = (): string => 'Длительность';
export const assistants_form_maxdurationdesc = (): string => 'Максимальная длительность звонка.';
export const assistants_form_message = (): string => 'Сообщение';
export const assistants_form_name = (): string => 'Имя';
export const assistants_form_nameplaceholder = (): string => 'например, Алекс из поддержки';
export const assistants_form_namerequired = (): string => 'Введите имя ассистента';
export const assistants_form_recording = (): string => 'Запись разговора';
export const assistants_form_recordingconsentmessage = (): string => 'Сообщение о согласии';
export const assistants_form_recordingconsentmessageplaceholder = (): string =>
	'Этот звонок может быть записан в целях контроля качества.';
export const assistants_form_recordingdesc = (): string => 'Настройка записи разговоров и уведомления о записи.';
export const assistants_form_retrydelayminutes = (): string => 'Интервал (мин)';
export const assistants_form_retrymaxattempts = (): string => 'Максимум попыток';
export const assistants_form_selfimprove = (): string => 'Самообучение';
export const assistants_form_selfimprovedesc = (): string =>
	'Ассистент учится на каждом звонке и автоматически улучшает своё поведение. Отключено по умолчанию.';
export const assistants_form_selfimproveenabled = (): string => 'Включить самообучение';
export const assistants_form_sendfirstmessage = (): string => 'Начать звонок с приветствия';
export const assistants_form_silencetimeout = (): string => 'Терпение';
export const assistants_form_silencetimeoutdesc = (): string => 'Время ожидания до завершения тихого звонка.';
export const assistants_form_smstool = (): string => 'Отправка SMS';
export const assistants_form_smstooldesc = (): string =>
	'Разрешить ассистенту отправлять SMS со ссылками и подробностями.';
export const assistants_form_systemprompt = (): string => 'Инструкции';
export const assistants_form_systempromptdesc = (): string => 'Как ваш ассистент должен себя вести.';
export const assistants_form_systempromptplaceholder = (): string =>
	'Вы — дружелюбный ассистент службы поддержки клиентов...';
export const assistants_form_temperature = (): string => 'Креативность';
export const assistants_form_temperaturebalanced = (): string => 'Сбалансированный';
export const assistants_form_temperaturecreative = (): string => 'Творческий';
export const assistants_form_temperatureprecise = (): string => 'Точный';
export const assistants_form_tools = (): string => 'Навыки';
export const assistants_form_toolsdesc = (): string => 'Что умеет ваш ассистент.';
export const assistants_form_toolsjsoninvalid = (): string => 'Неверный синтаксис JSON';
export const assistants_form_toolsjsonmustbearray = (): string => 'Пользовательские навыки должны быть JSON-массивом';
export const assistants_form_transcriptemailduplicate = (): string => 'Этот адрес уже добавлен';
export const assistants_form_transcriptemailhelp = (): string => 'Можно указать нескольких получателей.';
export const assistants_form_transcriptemailinvalid = (): string => 'Введите корректный адрес электронной почты';
export const assistants_form_transcriptemailplaceholder = (): string => 'email@example.com';
export const assistants_form_transcriptemails = (): string => 'Отправка результатов звонка';
export const assistants_form_transcriptemailsdesc = (): string =>
	'Отправлять транскрипции и резюме звонков этим получателям по почте после каждого звонка. Для личных уведомлений в Telegram или MAX откройте Настройки → Уведомления.';
export const assistants_form_transfertool = (): string => 'Перевод звонка';
export const assistants_form_transfertooldesc = (): string =>
	'Разрешить ассистенту переводить звонки на живого оператора.';
export const assistants_form_vadmode = (): string => 'Темп ответа';
export const assistants_form_vadmode_high = (): string => 'Отзывчивый';
export const assistants_form_vadmode_low = (): string => 'Терпеливый';
export const assistants_form_vadmode_medium = (): string => 'Сбалансированный';
export const assistants_form_voice = (): string => 'Голос';
export const assistants_form_voicemailaction = (): string => 'При обнаружении голосовой почты';
export const assistants_form_voicemailcontinue = (): string => 'Продолжить с ИИ';
export const assistants_form_voicemaildetection = (): string => 'Определение голосовой почты';
export const assistants_form_voicemaildetectiondesc = (): string =>
	'Распознавание автоответчиков и систем голосовой почты.';
export const assistants_form_voicemailhangup = (): string => 'Сразу завершить звонок';
export const assistants_form_voicemailleavemessage = (): string => 'Оставить сообщение';
export const assistants_form_voicemailmessage = (): string => 'Сообщение на голосовую почту';
export const assistants_form_voicemailmessageplaceholder = (): string =>
	'Здравствуйте, пожалуйста, перезвоните нам при возможности.';
export const assistants_knowledge_description = (): string =>
	'Выберите файлы и сайты, которые ассистент сможет использовать во время звонков.';
export const assistants_knowledge_manage = (): string => 'Управление базой знаний';
export const assistants_knowledge_nosources = (): string => 'Нет источников знаний';
export const assistants_knowledge_title = (): string => 'База знаний';
export const assistants_leaderboard_busiest = (): string => 'Самый активный';
export const assistants_leaderboard_fastestresolver = (): string => 'Самый быстрый';
export const assistants_leaderboard_mostcosteffective = (): string => 'Самый экономичный';
export const assistants_leaderboard_needsattention = (): string => 'Требует внимания';
export const assistants_leaderboard_nodata = (): string => 'Недостаточно данных';
export const assistants_leaderboard_topperformer = (): string => 'Самый эффективный';
export const assistants_newassistant = (): string => 'Нанять';
export const assistants_noassistants = (): string => 'Ассистентов пока нет';
export const assistants_noassistantsdescription = (): string =>
	'Наймите первого ассистента, чтобы начать обрабатывать звонки.';
export const assistants_roles_appointment_agent_description = (): string => 'Запись, перенос и подтверждение встреч.';
export const assistants_roles_appointment_agent_name = (): string => 'Запись';
export const assistants_roles_appointment_agent_usecase = (): string =>
	'Запись к врачу, бронирование услуг, консультации';
export const assistants_roles_confirmation_agent_description = (): string =>
	'Подтверждение заказов, бронирований и доставок.';
export const assistants_roles_confirmation_agent_name = (): string => 'Подтверждение';
export const assistants_roles_confirmation_agent_usecase = (): string =>
	'Подтверждение заказов, бронирований, доставок';
export const assistants_roles_custom_description = (): string => 'Начать с нуля.';
export const assistants_roles_custom_name = (): string => 'Своя роль';
export const assistants_roles_custom_usecase = (): string => 'Создайте роль под ваши конкретные задачи';
export const assistants_roles_description = (): string =>
	'Выберите готовую роль, чтобы быстро начать работу с оптимальными настройками.';
export const assistants_roles_qualification_agent_description = (): string =>
	'Квалификация клиентов по бюджету, потребностям и срокам.';
export const assistants_roles_qualification_agent_name = (): string => 'Квалификация';
export const assistants_roles_qualification_agent_usecase = (): string =>
	'Квалификация клиентов, BANT-опрос, передача в CRM';
export const assistants_roles_reactivation_agent_description = (): string =>
	'Возврат клиентов, которые давно не обращались.';
export const assistants_roles_reactivation_agent_name = (): string => 'Реактивация';
export const assistants_roles_reactivation_agent_usecase = (): string => 'Реактивация спящей базы, возврат клиентов';
export const assistants_roles_reminder_agent_description = (): string => 'Напоминания об оплате и встречах.';
export const assistants_roles_reminder_agent_name = (): string => 'Напоминание';
export const assistants_roles_reminder_agent_usecase = (): string =>
	'Напоминания об оплате, подтверждение записей, продления';
export const assistants_roles_sales_agent_description = (): string =>
	'Исходящие звонки для продаж и квалификации клиентов.';
export const assistants_roles_sales_agent_name = (): string => 'Продажи';
export const assistants_roles_sales_agent_usecase = (): string => 'Привлечение клиентов, продажи, назначение встреч';
export const assistants_roles_satisfaction_agent_description = (): string =>
	'Опросы удовлетворённости клиентов и обратная связь.';
export const assistants_roles_satisfaction_agent_name = (): string => 'Удовлетворённость';
export const assistants_roles_satisfaction_agent_usecase = (): string =>
	'Опросы NPS, обратная связь, проверка качества';
export const assistants_roles_support_agent_description = (): string => 'Обработка обращений и решение проблем.';
export const assistants_roles_support_agent_name = (): string => 'Поддержка';
export const assistants_roles_support_agent_usecase = (): string =>
	'Поддержка клиентов, ответы на частые вопросы, решение проблем';
export const assistants_roles_title = (): string => 'Выберите роль';
export const assistants_savechanges = (): string => 'Сохранить';
export const assistants_starttestcall = (): string => 'Позвонить';
export const assistants_subtitle = (): string => 'Управление голосовыми ассистентами.';
export const assistants_table_actions = (): string => 'Действия';
export const assistants_table_calls = (): string => 'Звонки';
export const assistants_table_cost = (): string => 'Расходы';
export const assistants_table_created = (): string => 'Нанят';
export const assistants_table_name = (): string => 'Имя';
export const assistants_table_voice = (): string => 'Голос';
export const assistants_tabs_analytics = (): string => 'Эффективность';
export const assistants_tabs_configuration = (): string => 'Профиль';
export const assistants_test = (): string => 'Тестировать';
export const assistants_testcallnumberhint = (): string =>
	'Этот номер будет сохранён для будущих тестовых звонков (можно изменить в настройках)';
export const assistants_testcallstarted = (): string => 'Тестовый звонок запущен! Ваш телефон скоро зазвонит.';
export const assistants_testpanel_description = (): string => 'Попробуйте ассистента через звонок, чат или голос.';
export const assistants_testpanel_phone = (): string => 'Телефон';
export const assistants_testpanel_title = (): string => 'Протестируйте ассистента';
export const assistants_title = (): string => 'Ассистенты';
export const audioplayer_clicktoload = (): string => 'Нажмите для воспроизведения';
export const audioplayer_loadaudio = (): string => 'Загрузить аудиозапись';
export const audioplayer_loaderror = (): string => 'Не удалось загрузить аудио';
export const audioplayer_pause = (): string => 'Пауза';
export const audioplayer_play = (): string => 'Воспроизвести';
export const audioplayer_playbackspeed = (): string => 'Скорость воспроизведения';
export const audioplayer_playerlabel = (): string => 'Аудиоплеер';
export const audioplayer_retry = (): string => 'Повторить';
export const audioplayer_skipback = (): string => 'Назад на 10 секунд';
export const audioplayer_skipforward = (): string => 'Вперёд на 10 секунд';
export const auth_backtologin = (): string => 'Вернуться ко входу';
export const auth_checkspam = (): string => 'Проверьте папку «Спам» или';
export const auth_checkyouremail = (): string => 'Проверьте почту';
export const auth_checkyouremail_desc = (): string =>
	'Если профиль с такой почтой существует, мы отправили ссылку для сброса пароля.';
export const auth_confirmnewpassword = (): string => 'Подтвердите новый пароль';
export const auth_confirmpassword = (): string => 'Подтвердите пароль';
export const auth_createaccount = (): string => 'Создать профиль';
export const auth_didntreceive = (): string => 'Не получили письмо?';
export const auth_email = (): string => 'Электронная почта';
export const auth_emailplaceholder = (): string => 'you@example.com';
export const auth_forgotpassword = (): string => 'Забыли пароль?';
export const auth_forgotpassword_subtitle = (): string => 'Введите свою почту, и мы отправим ссылку для сброса.';
export const auth_forgotpassword_title = (): string => 'Забыли пароль?';
export const auth_hasaccount = (): string => 'Уже есть профиль?';
export const auth_invalidresetlink = (): string => 'Недействительная или просроченная ссылка';
export const auth_invalidresetlink_desc = (): string =>
	'Срок действия ссылки мог истечь, или она уже была использована.';
export const auth_invitedetected = (): string => 'Вас пригласили в рабочее пространство';
export const auth_loginsubtitle = (): string => 'Войдите в свой профиль.';
export const auth_loginwithinvite = (): string => 'Войдите, чтобы присоединиться к рабочему пространству';
export const auth_name = (): string => 'Имя';
export const auth_nameplaceholder = (): string => 'Иван Иванов';
export const auth_newpassword = (): string => 'Новый пароль';
export const auth_noaccount = (): string => 'Нет профиля?';
export const auth_password = (): string => 'Пароль';
export const auth_passwordresetdone = (): string => 'Пароль успешно сброшен';
export const auth_passwordresetdone_desc = (): string => 'Ваш пароль обновлён. Теперь вы можете войти с новым паролем.';
export const auth_registering = (): string => 'Создание профиля...';
export const auth_registersubtitle = (): string => 'Создайте профиль и начните работу.';
export const auth_registerwithinvite = (): string => 'Создайте профиль, чтобы присоединиться к рабочему пространству';
export const auth_requestnewlink = (): string => 'Запросить новую ссылку';
export const auth_resetpassword = (): string => 'Сброс пароля';
export const auth_resetpassword_btn = (): string => 'Сбросить пароль';
export const auth_resetpassword_subtitle = (): string => 'Введите новый пароль.';
export const auth_resettingpassword = (): string => 'Сброс...';
export const auth_sendingresetlink = (): string => 'Отправка...';
export const auth_sendresetlink = (): string => 'Отправить ссылку';
export const auth_sessionexpired = (): string => 'Сессия истекла. Войдите снова.';
export const auth_signin = (): string => 'Войти';
export const auth_signingin = (): string => 'Вход...';
export const auth_signup = (): string => 'Зарегистрироваться';
export const auth_welcomeback = (): string => 'С возвращением';
export const billing_auto_reload_amount = (): string => 'Пополнять на';
export const billing_auto_reload_description = (): string =>
	'Автоматически пополнять баланс, когда он опускается ниже порога.';
export const billing_auto_reload_invalid = (): string => 'Заполните порог и сумму пополнения.';
export const billing_auto_reload_requires_card = (): string => 'Чтобы включить автопополнение, привяжите карту.';
export const billing_auto_reload_save = (): string => 'Сохранить';
export const billing_auto_reload_threshold = (): string => 'Пополнять когда меньше';
export const billing_auto_reload_title = (): string => 'Автопополнение';
export const billing_balance_burn_label = (): string => 'Списание за активные номера';
export const billing_balance_burn_value = (p: { amount: string | number }): string => `${p.amount}/мес`;
export const billing_balance_description = (): string =>
	'Предоплаченный баланс. Списывается за минуты сверх включённых, аренду номеров и SMS.';
export const billing_balance_runway_days = (p: { days: number }): string =>
	plural(p.days, {
		one: `Хватит примерно на ${p.days} день при текущем расходе`,
		few: `Хватит примерно на ${p.days} дня при текущем расходе`,
		many: `Хватит примерно на ${p.days} дней при текущем расходе`,
		other: `Хватит примерно на ${p.days} дня при текущем расходе`
	});
export const billing_balance_title = (): string => 'Баланс';
export const billing_balance_topup = (): string => 'Пополнить';
export const billing_banner_balance_low_body = (): string => 'Пополните, чтобы не прерывать звонки.';
export const billing_banner_balance_low_heading = (): string => 'Баланс заканчивается';
export const billing_banner_bundle_exhausted_body = (): string => 'Пополните баланс, чтобы продолжить звонки.';
export const billing_banner_bundle_exhausted_heading = (): string => 'Включённые минуты закончились';
export const billing_banner_cta_adjust_cap = (): string => 'Изменить лимит';
export const billing_banner_cta_topup = (): string => 'Пополнить';
export const billing_banner_spend_cap_body = (): string =>
	'Звонки приостановлены до начала следующего периода или увеличения лимита.';
export const billing_banner_spend_cap_heading = (): string => 'Достигнут лимит расходов';
export const billing_spend_cap_amount = (): string => 'Лимит в месяц';
export const billing_spend_cap_description = (): string =>
	'Блокировать новые звонки при достижении лимита в текущем периоде.';
export const billing_spend_cap_invalid = (): string => 'Укажите сумму лимита больше нуля.';
export const billing_spend_cap_save = (): string => 'Сохранить';
export const billing_spend_cap_title = (): string => 'Лимит расходов';
export const billing_status_active = (): string => 'Активный';
export const billing_status_cancelled = (): string => 'Отменён';
export const billing_status_failed = (): string => 'Не удалось';
export const billing_status_past_due = (): string => 'Просрочен';
export const billing_status_pending = (): string => 'В обработке';
export const billing_status_refunded = (): string => 'Возвращено';
export const billing_status_succeeded = (): string => 'Успешно';
export const billing_status_trialing = (): string => 'Пробный период';
export const billing_topup_cancel = (): string => 'Отмена';
export const billing_topup_custom = (): string => 'Другая сумма';
export const billing_topup_description = (): string =>
	'Выберите сумму — деньги зачисляются на баланс сразу после оплаты.';
export const billing_topup_min_amount = (): string => 'Минимальная сумма пополнения — 100 ₽.';
export const billing_topup_save_card_hint = (): string => 'Карта автоматически сохранится для будущих списаний.';
export const billing_topup_submit = (): string => 'Оплатить';
export const billing_topup_title = (): string => 'Пополнить баланс';
export const calls_calldetails = (): string => 'Подробности звонка';
export const calls_calling = (): string => 'Вызов...';
export const calls_details_aiassistant = (): string => 'ИИ-ассистент';
export const calls_details_assistantconfig = (): string => 'Настройки ассистента';
export const calls_details_atcalltime = (): string => '(на момент звонка)';
export const calls_details_called = (): string => 'Вызываемый';
export const calls_details_callended = (): string => 'Звонок завершён';
export const calls_details_caller = (): string => 'Звонящий';
export const calls_details_callfaileddescription = (): string => 'Звонок завершился с ошибкой, сообщения не записаны.';
export const calls_details_callid = (): string => '№ звонка';
export const calls_details_callinformation = (): string => 'Просмотр транскрипции и деталей звонка';
export const calls_details_callinprogressdescription = (): string => 'Сообщения будут появляться по ходу разговора.';
export const calls_details_callsid = (): string => 'SID звонка';
export const calls_details_cancelcall = (): string => 'Отменить звонок';
export const calls_details_cancelling = (): string => 'Отмена...';
export const calls_details_contact = (): string => 'Контакт';
export const calls_details_conversation = (): string => 'Разговор';
export const calls_details_cost = (): string => 'Стоимость';
export const calls_details_created = (): string => 'Создан';
export const calls_details_customer = (): string => 'Клиент';
export const calls_details_downloadaudio = (): string => 'Скачать аудио';
export const calls_details_downloadtranscript = (): string => 'Скачать транскрипцию';
export const calls_details_duration = (): string => 'Длительность';
export const calls_details_ended = (): string => 'Завершён';
export const calls_details_endreason = (): string => 'Причина завершения';
export const calls_details_hangingup = (): string => 'Завершение...';
export const calls_details_hangup = (): string => 'Завершить';
export const calls_details_latency = (): string => 'Задержка';
export const calls_details_listen = (): string => 'Прослушать';
export const calls_details_message = (): string => 'Сообщение';
export const calls_details_messagesplural = (): string => 'Сообщения';
export const calls_details_mood = (): string => 'Настроение';
export const calls_details_moodaria_endedat = (p: { mood: string | number }): string =>
	`Завершился с настроением: ${p.mood}.`;
export const calls_details_moodaria_lowat = (p: { mood: string | number; turn: string | number }): string =>
	`Минимум — ${p.mood} на реплике ${p.turn}.`;
export const calls_details_moodaria_negative = (): string => 'негативное';
export const calls_details_moodaria_neutral = (): string => 'нейтральное';
export const calls_details_moodaria_peakat = (p: { mood: string | number; turn: string | number }): string =>
	`Максимум — ${p.mood} на реплике ${p.turn}.`;
export const calls_details_moodaria_positive = (): string => 'позитивное';
export const calls_details_moodaria_prefix = (p: { count: string | number }): string =>
	`Настроение звонящего на протяжении ${p.count} реплик.`;
export const calls_details_moodaria_startedat = (p: { mood: string | number }): string =>
	`Начался с настроением: ${p.mood}.`;
export const calls_details_moodaria_verynegative = (): string => 'очень негативное';
export const calls_details_moodaria_verypositive = (): string => 'очень позитивное';
export const calls_details_nomessages = (): string => 'Сообщения не записаны';
export const calls_details_nomessagesdescription = (): string => 'В этом звонке нет записанного разговора.';
export const calls_details_recording = (): string => 'Запись';
export const calls_details_scheduled = (): string => 'Запланирован';
export const calls_details_sentimentscoretooltip = (): string =>
	'Оценка от -1 (очень негативная) до +1 (очень позитивная)';
export const calls_details_started = (): string => 'Начат';
export const calls_details_stoplistening = (): string => 'Остановить прослушивание';
export const calls_details_summary = (): string => 'Резюме';
export const calls_details_timeline = (): string => 'Хронология';
export const calls_details_transcript = (): string => 'Транскрипция звонка';
export const calls_details_viewcurrentconfig = (): string => 'Текущие настройки';
export const calls_direction_incoming = (): string => 'Входящий';
export const calls_direction_incomingcall = (): string => 'Входящий звонок';
export const calls_direction_outgoing = (): string => 'Исходящий';
export const calls_direction_outgoingcall = (): string => 'Исходящий звонок';
export const calls_endreason_assistant_hangup = (): string => 'Ассистент завершил';
export const calls_endreason_assistant_request = (): string => 'Ассистент завершил звонок';
export const calls_endreason_error = (): string => 'Ошибка';
export const calls_endreason_heartbeat_timeout = (): string => 'Потеря соединения';
export const calls_endreason_max_duration_reached = (): string => 'Достигнута макс. длительность';
export const calls_endreason_silence_timeout = (): string => 'Завершён по тишине';
export const calls_endreason_unknown = (): string => 'Неизвестно';
export const calls_endreason_user_hangup = (): string => 'Собеседник завершил';
export const calls_endreason_voicemail_detected = (): string => 'Обнаружен автоответчик';
export const calls_exportcsv = (): string => 'Экспорт CSV';
export const calls_filters_all = (): string => 'Все';
export const calls_filters_completed = (): string => 'Завершённые';
export const calls_filters_searchplaceholder = (): string => 'Поиск по номеру телефона...';
export const calls_form_phonenumber = (): string => 'Номер телефона';
export const calls_form_phonenumberhelp = (): string => 'Введите номер телефона для звонка.';
export const calls_form_phonenumberinvalid = (): string =>
	'Введите корректный номер телефона в формате E.164 (например, +7 999 123 4567)';
export const calls_form_phonenumberplaceholder = (): string => '+7 999 123 4567';
export const calls_form_selectassistant = (): string => 'Выберите ассистента';
export const calls_newcall = (): string => 'Позвонить';
export const calls_nocalls = (): string => 'Звонков пока нет';
export const calls_nocallsdescription = (): string =>
	'Совершите звонок, чтобы увидеть его здесь. Вы получите транскрипцию, длительность и другую информацию.';
export const calls_sentiment_negative = (): string => 'Негативное';
export const calls_sentiment_neutral = (): string => 'Нейтральное';
export const calls_sentiment_positive = (): string => 'Позитивное';
export const calls_sortby = (): string => 'Сортировка';
export const calls_startcall = (): string => 'Позвонить';
export const calls_status_cancelled = (): string => 'Отменён';
export const calls_status_completed = (): string => 'Завершён';
export const calls_status_error = (): string => 'Ошибка';
export const calls_status_processing = (): string => 'Обработка';
export const calls_status_queued = (): string => 'В очереди';
export const calls_status_scheduled = (): string => 'Запланирован';
export const calls_stats_avgpercall = (): string => 'Среднее за звонок';
export const calls_subtitle = (): string => 'Просмотр и управление историей звонков.';
export const calls_table_assistant = (): string => 'Ассистент';
export const calls_table_created = (): string => 'Создан';
export const calls_table_direction = (): string => 'Направление';
export const calls_table_duration = (): string => 'Длительность';
export const calls_table_number = (): string => 'Номер';
export const calls_table_status = (): string => 'Статус';
export const calls_title = (): string => 'Звонки';
export const campaigns_actions_pause = (): string => 'Пауза';
export const campaigns_actions_start = (): string => 'Запустить';
export const campaigns_actions_stop = (): string => 'Остановить';
export const campaigns_clone = (): string => 'Дублировать';
export const campaigns_confirmcancel = (): string => 'Остановить эту кампанию? Это действие нельзя отменить.';
export const campaigns_confirmdelete = (): string => 'Удалить эту кампанию?';
export const campaigns_confirmrerun = (): string => 'Перезапустить эту кампанию?';
export const campaigns_confirmrerundesc = (): string =>
	'Кампания будет сброшена и запущена заново с теми же контактами. Предыдущая история звонков сохранится.';
export const campaigns_createcampaign = (): string => 'Создать';
export const campaigns_editcampaign = (): string => 'Редактировать конфигурацию кампании';
export const campaigns_filters_searchplaceholder = (): string => 'Поиск кампаний...';
export const campaigns_form_assistant = (): string => 'Ассистент';
export const campaigns_form_assistantrequired = (): string => 'Выберите ассистента';
export const campaigns_form_calllist = (): string => 'Контакты';
export const campaigns_form_contactname = (): string => 'Имя';
export const campaigns_form_contactsloaded = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} контакт загружен`,
		few: `${p.count} контакта загружено`,
		many: `${p.count} контактов загружено`,
		other: `${p.count} контактов загружено`
	});
export const campaigns_form_createdescription = (): string => 'Дайте кампании название.';
export const campaigns_form_createtitle = (): string => 'Начало работы';
export const campaigns_form_cronexpression = (): string => 'Cron';
export const campaigns_form_cronhelp = (): string => 'Например, 0 9 * * 1-5 — запуск в 9:00 по будням.';
export const campaigns_form_croninvalid = (): string => 'Некорректное cron-выражение';
export const campaigns_form_csvempty = (): string => 'CSV-файл пуст';
export const campaigns_form_csvformatexample = (): string =>
	'Формат: +7 999 123 4567,Иван Иванов (по одному на строку)';
export const campaigns_form_csvformathelp = (): string => 'Загрузите CSV-файл с номерами телефонов и именами.';
export const campaigns_form_csvinvalid = (): string => 'Некорректный формат CSV';
export const campaigns_form_csvinvalidformat = (): string => 'Некорректный формат файла. Загрузите файл .csv или .txt';
export const campaigns_form_csvinvalidphone = (p: { line: string | number; phone: string | number }): string =>
	`Некорректный номер телефона в строке ${p.line}: ${p.phone}`;
export const campaigns_form_csvnocontacts = (): string => 'В CSV не найдено корректных контактов';
export const campaigns_form_csvreaderror = (): string => 'Не удалось прочитать CSV-файл';
export const campaigns_form_csvuploadsuccess = (p: { count: string | number }): string =>
	`Успешно загружено контактов: ${p.count}`;
export const campaigns_form_description = (): string => 'Описание';
export const campaigns_form_descriptionplaceholder = (): string => 'О чём эта кампания?';
export const campaigns_form_dropcsvhere = (): string => 'Перетащите CSV-файл сюда';
export const campaigns_form_existingcontacts = (): string => 'Существующие контакты';
export const campaigns_form_immediate = (): string => 'Запустить сейчас';
export const campaigns_form_name = (): string => 'Название';
export const campaigns_form_nameplaceholder = (): string => 'Например, Январский обзвон';
export const campaigns_form_namerequired = (): string => 'Введите название кампании';
export const campaigns_form_nocontacts = (): string => 'Загрузите CSV-файл с контактами';
export const campaigns_form_orclicktobrowse = (): string => 'или нажмите для выбора';
export const campaigns_form_phone = (): string => 'Телефон';
export const campaigns_form_recurring = (): string => 'Повторяющаяся';
export const campaigns_form_scheduled = (): string => 'Запланировать';
export const campaigns_form_scheduledat = (): string => 'Начать в';
export const campaigns_form_schedulehelp = (): string => 'Выберите время начала обзвона контактов.';
export const campaigns_form_scheduletype = (): string => 'Расписание';
export const campaigns_form_selectdatetime = (): string => 'Выберите дату и время';
export const campaigns_form_showingfirst50 = (): string => 'Показаны первые 50 контактов';
export const campaigns_form_subtitle = (): string => 'Спланируйте следующий обзвон.';
export const campaigns_form_total = (): string => 'всего';
export const campaigns_form_uploadcsv = (): string => 'Перетащите CSV-файл для импорта';
export const campaigns_newcampaign = (): string => 'Новая кампания';
export const campaigns_nocampaigns = (): string => 'Кампаний пока нет';
export const campaigns_nocampaignsdescription = (): string =>
	'Создайте первую кампанию, чтобы связаться сразу с несколькими контактами.';
export const campaigns_removecontacts = (): string => 'Удалить контакты';
export const campaigns_rerun = (): string => 'Перезапустить';
export const campaigns_stats_completed = (): string => 'Завершено';
export const campaigns_stats_failed = (): string => 'Неуспешно';
export const campaigns_stats_successful = (): string => 'Успешно';
export const campaigns_stats_totalcontacts = (): string => 'Контакты';
export const campaigns_status_completed = (): string => 'Завершена';
export const campaigns_status_draft = (): string => 'Черновик';
export const campaigns_status_paused = (): string => 'Приостановлена';
export const campaigns_status_running = (): string => 'Выполняется';
export const campaigns_status_scheduled = (): string => 'Запланирована';
export const campaigns_status_stopped = (): string => 'Остановлена';
export const campaigns_subtitle = (): string => 'Массовый обзвон контактов с помощью ассистентов.';
export const campaigns_table_assistant = (): string => 'Ассистент';
export const campaigns_table_contacts = (): string => 'Контакты';
export const campaigns_table_contacts_count = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} контакт`,
		few: `${p.count} контакта`,
		many: `${p.count} контактов`,
		other: `${p.count} контакта`
	});
export const campaigns_table_created = (): string => 'Создана';
export const campaigns_table_name = (): string => 'Название';
export const campaigns_table_progress = (): string => 'Прогресс';
export const campaigns_table_status = (): string => 'Статус';
export const campaigns_tabs_overview = (): string => 'Обзор';
export const campaigns_title = (): string => 'Кампании';
export const campaigns_viewcampaign = (): string => 'Просмотр кампании';
export const commandpalette_actions_newassistant = (): string => 'Создать нового ассистента';
export const commandpalette_actions_newcampaign = (): string => 'Создать новую кампанию';
export const commandpalette_actions_toggletheme = (): string => 'Переключить тему';
export const commandpalette_footer_close = (): string => 'Закрыть';
export const commandpalette_footer_navigate = (): string => 'Перейти';
export const commandpalette_footer_select = (): string => 'Выбрать';
export const commandpalette_groups_actions = (): string => 'Действия';
export const commandpalette_groups_assistants = (): string => 'Ассистенты';
export const commandpalette_groups_navigation = (): string => 'Навигация';
export const commandpalette_groups_recentcalls = (): string => 'Недавние звонки';
export const commandpalette_hint = (): string => 'Поиск';
export const commandpalette_noresults = (): string => 'Ничего не найдено.';
export const commandpalette_placeholder = (): string => 'Введите команду или поисковый запрос...';
export const commandpalette_title = (): string => 'Палитра команд';
export const common_actions = (): string => 'Действия';
export const common_add = (): string => 'Добавить';
export const common_all = (): string => 'Все';
export const common_cancel = (): string => 'Отмена';
export const common_callsCount = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} звонок`,
		few: `${p.count} звонка`,
		many: `${p.count} звонков`,
		other: `${p.count} звонков`
	});
export const common_clearfilters = (): string => 'Сбросить фильтры';
export const common_close = (): string => 'Закрыть';
export const common_confirm = (): string => 'Подтвердить';
export const common_copy = (): string => 'Копировать';
export const common_copylink = (): string => 'Копировать ссылку';
export const common_create = (): string => 'Создать';
export const common_default = (): string => 'По умолчанию';
export const common_delete = (): string => 'Удалить';
export const common_document = (): string => 'документ';
export const common_documents = (): string => 'документы';
export const common_done = (): string => 'Готово';
export const common_edit = (): string => 'Редактировать';
export const common_file = (): string => 'файл';
export const common_files = (): string => 'файлы';
export const common_filter = (): string => 'Фильтр';
export const common_from = (): string => 'От';
export const common_goback = (): string => 'Назад';
export const common_home = (): string => 'Главная';
export const common_noresults = (): string => 'Ничего не найдено';
export const common_optional = (): string => 'необязательно';
export const common_preview = (): string => 'Предпросмотр';
export const common_remove = (): string => 'Удалить';
export const common_retry = (): string => 'Повторить';
export const common_save = (): string => 'Сохранить';
export const common_saved = (): string => 'Сохранено';
export const common_search = (): string => 'Поиск';
export const common_status = (): string => 'Статус';
export const common_to = (): string => 'Кому';
export const common_total = (): string => 'Итого';
export const common_unknown = (): string => 'Неизвестно';
export const common_unsavedchanges_description = (): string =>
	'У вас есть несохранённые изменения, которые будут потеряны при уходе со страницы.';
export const common_unsavedchanges_discard = (): string => 'Уйти';
export const common_unsavedchanges_keep = (): string => 'Остаться';
export const common_unsavedchanges_title = (): string => 'Несохранённые изменения';
export const common_view = (): string => 'Просмотр';
export const common_viewall = (): string => 'Показать все';
export const csv_callednumber = (): string => 'Вызываемый номер';
export const csv_cost = (): string => 'Стоимость';
export const csv_date = (): string => 'Дата';
export const csv_direction = (): string => 'Направление';
export const csv_duration = (): string => 'Длительность (с)';
export const csv_outgoingnumber = (): string => 'Исходящий номер';
export const csv_status = (): string => 'Статус';
export const dashboard_alltime = (): string => 'За всё время';
export const dashboard_avgpercall = (p: { value: string | number }): string => `В среднем ${p.value}`;
export const dashboard_callactivity = (): string => 'Активность звонков';
export const dashboard_callactivitydesc = (): string => 'Динамика количества звонков.';
export const dashboard_chartbar_aria = (p: { count: number; date: string }): string =>
	`${common_callsCount({ count: p.count })} ${p.date}`;
export const dashboard_completed = (): string => 'Завершено';
export const dashboard_completedCount = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} завершён`,
		few: `${p.count} завершено`,
		many: `${p.count} завершено`,
		other: `${p.count} завершено`
	});
export const dashboard_createfirstassistant = (): string => 'Создайте первого ассистента';
export const dashboard_error = (): string => 'Ошибка';
export const dashboard_errorCount = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} ошибка`,
		few: `${p.count} ошибки`,
		many: `${p.count} ошибок`,
		other: `${p.count} ошибок`
	});
export const dashboard_errorrate = (): string => 'Процент ошибок';
export const dashboard_failedcalls = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} неуспешный звонок`,
		few: `${p.count} неуспешных звонка`,
		many: `${p.count} неуспешных звонков`,
		other: `${p.count} неуспешных звонков`
	});
export const dashboard_activephones = (): string => 'Активные номера';
export const dashboard_makefirstcall = (): string => 'Совершите первый звонок';
export const dashboard_manageassistants = (): string => 'Управление ассистентами →';
export const dashboard_managephones = (): string => 'Управление номерами →';
export const dashboard_nocalldata = (): string => 'Нет данных о звонках';
export const dashboard_nocallsdescription = (): string =>
	'Создайте первого ассистента, чтобы начать обрабатывать звонки.';
export const dashboard_nocallsinperiod = (): string => 'Нет звонков за этот период';
export const dashboard_nocallsyet = (): string => 'Звонков пока нет';
export const dashboard_nosentimentdata = (): string => 'Нет данных о настроении';
export const dashboard_period30d = (): string => '30 дней';
export const dashboard_period7d = (): string => '7 дней';
export const dashboard_period90d = (): string => '90 дней';
export const dashboard_period_month = (): string => 'Месяц';
export const dashboard_period_month_label = (): string => 'За последние 30 дней';
export const dashboard_period_quarter = (): string => 'Квартал';
export const dashboard_period_quarter_label = (): string => 'За последние 90 дней';
export const dashboard_period_week = (): string => 'Неделя';
export const dashboard_period_week_label = (): string => 'За последние 7 дней';
export const dashboard_period_year = (): string => 'Год';
export const dashboard_period_year_label = (): string => 'За последний год';
export const dashboard_recentcalls = (): string => 'Недавние звонки';
export const dashboard_recentcallsdesc = (): string => 'Последние разговоры и их результаты.';
export const dashboard_sentimentanalyzed = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} завершённый звонок`,
		few: `${p.count} завершённых звонка`,
		many: `${p.count} завершённых звонков`,
		other: `${p.count} завершённых звонков`
	});
export const dashboard_sentimentbreakdown = (): string => 'Анализ настроения';
export const dashboard_sentimentdesc = (): string => 'Тональность разговоров.';
export const dashboard_sentimentnegative = (): string => 'Негативное';
export const dashboard_sentimentneutral = (): string => 'Нейтральное';
export const dashboard_sentimentpositive = (): string => 'Позитивное';
export const dashboard_subtitle = (): string => 'Как работает ваша ИИ-команда.';
export const dashboard_successrate = (): string => 'Процент успеха';
export const dashboard_suspendedphones_title = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} номер приостановлен`,
		few: `${p.count} номера приостановлены`,
		many: `${p.count} номеров приостановлены`,
		other: `${p.count} номеров приостановлены`
	});
export const dashboard_suspendedphones_description = (): string =>
	'Звонки на эти номера не принимаются. Пополните баланс — номера автоматически вернутся в работу.';
export const dashboard_suspendedphones_view = (): string => 'К номерам';
export const dashboard_suspendedphones_topup = (): string => 'Пополнить';
export const dashboard_title = (): string => 'Сводка';
export const dashboard_totalassistants = (): string => 'Ассистенты';
export const dashboard_totalcalls = (): string => 'Всего звонков';
export const dashboard_totalcost = (): string => 'Общая стоимость';
export const dashboard_totalduration = (): string => 'Общая длительность';
export const errors_accessdenied = (): string => 'Доступ запрещён';
export const errors_accessdenieddesc = (): string => 'У вас нет прав для доступа к этому ресурсу.';
export const errors_assistantnotfound = (): string => 'Ассистент не найден';
export const errors_failedtoaddwebsite = (): string => 'Не удалось добавить сайт';
export const errors_failedtocancelcall = (): string => 'Не удалось отменить звонок';
export const errors_failedtoclone = (): string => 'Не удалось дублировать ассистента';
export const errors_failedtoclonecampaign = (): string => 'Не удалось дублировать кампанию';
export const errors_failedtocrawlwebsite = (): string => 'Не удалось начать чтение';
export const errors_failedtocreate = (): string => 'Не удалось создать';
export const errors_failedtoattachsip = (): string => 'Не удалось подключить SIP-транк';
export const errors_failedtocreatephonenumber = (): string => 'Не удалось добавить номер телефона';
export const errors_failedtodelete = (): string => 'Не удалось удалить';
export const errors_failedtodeletedocument = (): string => 'Не удалось удалить документ';
export const errors_failedtodeletepage = (): string => 'Не удалось удалить страницу';
export const errors_failedtodeletephonenumber = (): string => 'Не удалось удалить номер телефона';
export const errors_failedtodeletewebsite = (): string => 'Не удалось удалить сайт';
export const errors_failedtodownload = (): string => 'Не удалось скачать запись';
export const errors_failedtohangup = (): string => 'Не удалось завершить звонок';
export const errors_failedtoinitiatecall = (): string => 'Не удалось начать звонок';
export const errors_failedtoloadassistants = (): string => 'Не удалось загрузить ассистентов';
export const errors_failedtoloadcall = (): string => 'Не удалось загрузить звонок';
export const errors_failedtoloadcalls = (): string => 'Не удалось загрузить звонки';
export const errors_failedtoloaddata = (): string => 'Не удалось загрузить данные';
export const errors_failedtoloadpages = (): string => 'Не удалось загрузить страницы';
export const errors_failedtorefreshpage = (): string => 'Не удалось обновить страницу';
export const errors_failedtosendwhisper = (): string => 'Не удалось отправить подсказку';
export const errors_failedtostarttestcall = (): string => 'Не удалось начать тестовый звонок';
export const errors_failedtoupdate = (): string => 'Не удалось обновить';
export const errors_failedtoupdatepage = (): string => 'Не удалось обновить страницу';
export const errors_failedtoupdatephonenumber = (): string => 'Не удалось обновить номер телефона';
export const errors_generic = (): string => 'Что-то пошло не так. Попробуйте снова.';
export const errors_initiatedemocall = (): string => 'Не удалось начать демо-звонок';
export const errors_invalidphone = (): string => 'Некорректный номер телефона';
export const errors_invalidrequest = (): string => 'Некорректный запрос';
export const errors_loadingdata = (): string => 'Не удалось загрузить данные';
export const errors_networkconnect = (): string => 'Не удалось подключиться';
export const errors_networkreconnect = (): string => 'Не удалось подключиться после нескольких попыток';
export const errors_pagenotfound = (): string => 'Страница не найдена';
export const errors_pagenotfounddesc = (): string => 'Запрашиваемая страница не существует или была перемещена.';
export const errors_requestfailed = (p: { code: number }): string => `Ошибка запроса (код ${p.code})`;
export const errors_servererror = (): string => 'Ошибка сервера';
export const errors_servererrordesc = (): string => 'Возникла проблема при обработке запроса. Попробуйте позже.';
export const errors_serviceunavailable = (): string => 'Сервис временно недоступен';
export const errors_unexpectederror = (): string => 'Произошла непредвиденная ошибка.';
export const errors_validationerror = (): string => 'Проверьте введённые данные';
export const errors_verticalnotfound = (): string => 'Отраслевое решение не найдено';
export const integrations_amocrm_description = (): string =>
	'Передавайте лиды из звонков в воронку amoCRM автоматически.';
export const integrations_amocrm_field_access_token = (): string => 'Долгоживущий токен доступа';
export const integrations_amocrm_field_access_token_help = (): string =>
	'Создайте его в amoCRM в разделе «Настройки → Интеграции».';
export const integrations_amocrm_field_subdomain = (): string => 'Поддомен amoCRM';
export const integrations_amocrm_field_subdomain_help = (): string =>
	'Часть адреса до .amocrm.ru — например, acme для acme.amocrm.ru.';
export const integrations_amocrm_name = (): string => 'amoCRM';
export const integrations_bitrix24_description = (): string =>
	'Передавайте лиды из звонков в портал Bitrix24 через входящий вебхук.';
export const integrations_bitrix24_field_webhook_url = (): string => 'URL входящего вебхука';
export const integrations_bitrix24_field_webhook_url_help = (): string =>
	'Bitrix24 → «Разработчикам» → «Входящий вебхук». Скопируйте полный URL.';
export const integrations_bitrix24_name = (): string => 'Bitrix24';
export const integrations_bnovo_description = (): string =>
	'Проверяйте доступность номеров и бронируйте их в Bnovo PMS.';
export const integrations_bnovo_field_account_id = (): string => 'ID аккаунта';
export const integrations_bnovo_field_account_id_help = (): string =>
	'Найдите его в Bnovo PMS в разделе «Настройки → API».';
export const integrations_bnovo_field_password = (): string => 'API-пароль';
export const integrations_bnovo_field_password_help = (): string =>
	'Сгенерируйте API-пароль в Bnovo PMS в разделе «Настройки → API».';
export const integrations_bnovo_name = (): string => 'Bnovo';
export const integrations_cancel = (): string => 'Отмена';
export const integrations_confirmdelete = (): string => 'Отключить интеграцию?';
export const integrations_confirmdeletedesc = (): string =>
	'Подключённый профиль будет удалён, и ассистенты больше не смогут вызывать его инструменты.';
export const integrations_connect = (): string => 'Подключить';
export const integrations_connectbutton = (): string => 'Подключить';
export const integrations_connecting = (): string => 'Подключение…';
export const integrations_connectmore = (): string => 'Подключить ещё';
export const integrations_connectprovider = (p: { provider: string | number }): string => `Подключить ${p.provider}`;
export const integrations_delete = (): string => 'Отключить';
export const integrations_deleteerror = (): string => 'Не удалось отключить интеграцию';
export const integrations_displayname = (): string => 'Название';
export const integrations_displaynamehelp = (): string => 'Видно только в этом кабинете — выберите узнаваемое имя.';
export const integrations_displaynameplaceholder = (): string => 'Салон — главный филиал';
export const integrations_iiko_description = (): string =>
	'Создавайте брони столов и принимайте заказы на доставку в iiko Cloud.';
export const integrations_iiko_field_api_login = (): string => 'API-логин';
export const integrations_iiko_field_api_login_help = (): string =>
	'Запросите его в iikoWeb в разделе «Внешние приложения».';
export const integrations_iiko_name = (): string => 'iiko';
export const integrations_loaderror = (): string => 'Не удалось загрузить интеграции';
export const integrations_retailcrm_description = (): string =>
	'Создавайте заказы и ищите клиентов в retailCRM прямо во время звонка.';
export const integrations_retailcrm_field_api_key = (): string => 'API-ключ';
export const integrations_retailcrm_field_api_key_help = (): string =>
	'Создайте его в retailCRM в разделе «Настройки → Интеграции → Ключи доступа к API».';
export const integrations_retailcrm_field_subdomain = (): string => 'Поддомен retailCRM';
export const integrations_retailcrm_field_subdomain_help = (): string =>
	'Часть адреса до .retailcrm.ru — например, acme для acme.retailcrm.ru.';
export const integrations_retailcrm_name = (): string => 'retailCRM';
export const integrations_savederror = (): string => 'Не удалось сохранить интеграцию';
export const integrations_savedsuccess = (): string => 'Интеграция подключена';
export const integrations_status_active = (): string => 'Активна';
export const integrations_status_disabled = (): string => 'Отключена';
export const integrations_status_error = (): string => 'Ошибка';
export const integrations_status_needs_reauth = (): string => 'Требуется переподключение';
export const integrations_subtitle = (): string => 'Подключите внешние CRM и системы бронирования.';
export const integrations_title = (): string => 'Интеграции';
export const integrations_tools = (): string => 'Доступные инструменты';
export const integrations_yclients_description = (): string =>
	'Изучайте услуги, ищите свободное время и бронируйте посещение в YCLIENTS.';
export const integrations_yclients_field_company_id = (): string => 'ID филиала';
export const integrations_yclients_field_company_id_help = (): string =>
	'Найдите его в YCLIENTS в разделе «Настройки → Аккаунт».';
export const integrations_yclients_field_user_token = (): string => 'Пользовательский токен';
export const integrations_yclients_field_user_token_help = (): string =>
	'Сгенерируйте его в YCLIENTS в разделе «Настройки → Доступ к API».';
export const integrations_yclients_name = (): string => 'YCLIENTS';
export const knowledge_addwebsite = (): string => 'Добавить сайт';
export const knowledge_addwebsitedesc = (): string =>
	'Вставьте адрес сайта, и мы автоматически прочитаем и изучим его содержимое для вашей базы знаний.';
export const knowledge_addwebsitetitle = (): string => 'Добавить сайт';
export const knowledge_collapseall = (): string => 'Свернуть все';
export const knowledge_columndate = (): string => 'Загружен';
export const knowledge_columnname = (): string => 'Название';
export const knowledge_columnsize = (): string => 'Размер';
export const knowledge_columnstatus = (): string => 'Статус';
export const knowledge_deletedocumentconfirm = (): string =>
	'Вы уверены, что хотите удалить этот документ? Это действие нельзя отменить.';
export const knowledge_deletedocumenttitle = (): string => 'Удаление документа';
export const knowledge_description = (): string => 'Помогите ассистентам отвечать на вопросы.';
export const knowledge_documentsdescription = (): string => 'Загрузите документы в базу знаний.';
export const knowledge_documentstab = (): string => 'Документы';
export const knowledge_documentstitle = (): string => 'Документы';
export const knowledge_download = (): string => 'Скачать';
export const knowledge_dropfileshere = (): string => 'Перетащите файлы сюда';
export const knowledge_expandall = (): string => 'Развернуть все';
export const knowledge_nodocuments = (): string => 'Документов пока нет';
export const knowledge_nodocumentshint = (): string => 'Дайте вашей ИИ-команде необходимые знания.';
export const knowledge_nopages = (): string => 'Страниц пока нет';
export const knowledge_nopageshint = (): string => 'Страницы появятся здесь после чтения сайта.';
export const knowledge_nowebsites = (): string => 'Сайтов пока нет';
export const knowledge_nowebsiteshint = (): string =>
	'Добавьте адрес сайта для автоматического чтения и изучения его содержимого.';
export const knowledge_orclicktobrowse = (): string => 'или нажмите для выбора';
export const knowledge_pagecolumncrawled = (): string => 'Последнее чтение';
export const knowledge_pagecolumnlocked = (): string => 'Заблокирована';
export const knowledge_pagecolumnstatus = (): string => 'Статус';
export const knowledge_pagecolumntitle = (): string => 'Страница';
export const knowledge_pagecontent = (): string => 'Содержимое';
export const knowledge_pageeditordesc = (): string =>
	'Отредактируйте содержимое страницы. При сохранении страница будет заблокирована от будущих обновлений.';
export const knowledge_pageeditortitle = (): string => 'Редактирование содержимого страницы';
export const knowledge_pagelocked = (): string => 'Заблокирована';
export const knowledge_pagelockedhint = (): string => 'Заблокированные страницы пропускаются при обновлении.';
export const knowledge_pagerefresh = (): string => 'Обновить';
export const knowledge_pagesdescription = (p: { name: string | number }): string => `Страницы сайта ${p.name}`;
export const knowledge_pagestitle = (): string => 'Страницы';
export const knowledge_pageurl = (): string => 'Адрес';
export const knowledge_pagewordcount = (): string => 'Слова';
export const knowledge_statusfailed = (): string => 'Ошибка';
export const knowledge_statusprocessing = (): string => 'Обработка';
export const knowledge_statusready = (): string => 'Готов';
export const knowledge_supportedformats = (): string => 'PDF, DOCX, TXT и Markdown файлы до 20 МБ';
export const knowledge_title = (): string => 'База знаний';
export const knowledge_uploading = (): string => 'Загрузка...';
export const knowledge_websiteautoupdate = (): string => 'Автообновление';
export const knowledge_websitecolumncrawled = (): string => 'Последнее чтение';
export const knowledge_websitecolumnname = (): string => 'Сайт';
export const knowledge_websitecolumnpages = (): string => 'Страницы';
export const knowledge_websitecolumnstatus = (): string => 'Статус';
export const knowledge_websitecrawlerrortitle = (): string => 'Ошибка чтения';
export const knowledge_websitecrawling = (p: { max_pages: string | number; pages_crawled: string | number }): string =>
	`Чтение... ${p.pages_crawled} из ${p.max_pages} страниц`;
export const knowledge_websitecrawlstarting = (): string => 'Начало чтения...';
export const knowledge_websitedeleteconfirm = (): string =>
	'Вы уверены, что хотите удалить этот сайт и все его страницы? Это действие нельзя отменить.';
export const knowledge_websitedeletetitle = (): string => 'Удаление сайта';
export const knowledge_websitefrequencydaily = (): string => 'Ежедневно';
export const knowledge_websitefrequencymonthly = (): string => 'Ежемесячно';
export const knowledge_websitefrequencyweekly = (): string => 'Еженедельно';
export const knowledge_websitemaxdepth = (): string => 'Глубина страниц';
export const knowledge_websitemaxpages = (): string => 'Макс. страниц';
export const knowledge_websitename = (): string => 'Название';
export const knowledge_websitenameplaceholder = (): string => 'Мой сайт';
export const knowledge_websiteoptions = (): string => 'Показать параметры';
export const knowledge_websitepages = (p: { count: string | number }): string => `${p.count} страниц`;
export const knowledge_websiterecrawl = (): string => 'Перечитать';
export const knowledge_websitesdescription = (): string => 'Чтение сайтов для автоматического изучения их содержимого.';
export const knowledge_websitestab = (): string => 'Сайты';
export const knowledge_websitestatuscrawling = (): string => 'Чтение';
export const knowledge_websitestatusfailed = (): string => 'Ошибка';
export const knowledge_websitestatusidle = (): string => 'Ожидание';
export const knowledge_websiteupdatefrequency = (): string => 'Частота обновления';
export const knowledge_websiteurl = (): string => 'Адрес сайта';
export const knowledge_websiteurlplaceholder = (): string => 'https://example.com';
export const knowledge_websiteviewpages = (): string => 'Просмотр страниц';
export const live_callcompleted = (p: { duration: string | number }): string => `Звонок завершён (${p.duration})`;
export const live_callendedwitherror = (p: { error: string | number }): string =>
	`Звонок завершился с ошибкой: ${p.error}`;
export const live_callslist = (): string => 'Активные звонки';
export const live_callslistdesc = (): string => 'Выберите звонок для просмотра транскрипции.';
export const live_connected = (): string => 'Подключено';
export const live_connecting = (): string => 'Подключение...';
export const live_disconnected = (): string => 'Отключено';
export const live_noactivecalls = (): string => 'Нет активных звонков';
export const live_nocallselected = (): string => 'Звонок не выбран';
export const live_nomessages = (): string => 'Сообщений пока нет';
export const live_reconnect = (): string => 'Переподключиться';
export const live_selectcallhint = (): string => 'Выберите звонок из списка для просмотра транскрипции.';
export const live_selectcalltoview = (): string => 'Выберите звонок для просмотра транскрипции.';
export const live_subtitle = (): string => 'Все звонки в реальном времени.';
export const live_title = (): string => 'Мониторинг';
export const live_transcriptiontitle = (): string => 'Транскрипция в реальном времени';
export const live_transcriptionwillappear = (): string => 'Сообщения будут появляться по ходу разговора';
export const live_viewdetails = (): string => 'Подробности звонка';
export const live_waitingforcalls = (): string => 'Звонки появятся здесь после начала.';
export const live_waitingfortranscription = (): string => 'Ожидание транскрипции...';
export const markdown_nothingtopreview = (): string => 'Нечего показать';
export const messagelist_scrolltolatest = (): string => 'К последнему сообщению';
export const nav_assistants = (): string => 'Ассистенты';
export const nav_calls = (): string => 'Звонки';
export const nav_campaigns = (): string => 'Кампании';
export const nav_collapsesidebar = (): string => 'Свернуть меню';
export const nav_darkmode = (): string => 'Ночь';
export const nav_dashboard = (): string => 'Главная';
export const nav_expandsidebar = (): string => 'Развернуть меню';
export const nav_integrations = (): string => 'Интеграции';
export const nav_knowledge = (): string => 'База знаний';
export const nav_lightmode = (): string => 'День';
export const nav_live = (): string => 'Мониторинг';
export const nav_logout = (): string => 'Выйти';
export const nav_mainnavigation = (): string => 'Основная навигация';
export const nav_search = (): string => 'Поиск';
export const nav_settings = (): string => 'Настройки';
export const nav_sidebar = (): string => 'Боковое меню';
export const nav_skiptocontent = (): string => 'Перейти к содержимому';
export const notifications_channel_email_description = (): string => 'Получайте уведомления на адрес вашего аккаунта.';
export const notifications_channel_email_name = (): string => 'Электронная почта';
export const notifications_channel_max_description = (): string =>
	'Получайте уведомления в мессенджере MAX через бота Аллоя.';
export const notifications_channel_max_name = (): string => 'MAX';
export const notifications_channel_telegram_description = (): string =>
	'Получайте уведомления в Telegram через бота Аллоя.';
export const notifications_channel_telegram_name = (): string => 'Telegram';
export const pagination_firstpage = (): string => 'Первая страница';
export const pagination_lastpage = (): string => 'Последняя страница';
export const pagination_nextpage = (): string => 'Следующая страница';
export const pagination_page = (p: { current: string | number; total: string | number }): string =>
	`Страница ${p.current} из ${p.total}`;
export const pagination_previouspage = (): string => 'Предыдущая страница';
export const pagination_showing = (p: { from: string | number; to: string | number; total: string | number }): string =>
	`Показано ${p.from}–${p.to} из ${p.total}`;
export const playground_authexpired = (): string => 'Сессия истекла';
export const playground_chat = (): string => 'Чат';
export const playground_connecting = (): string => 'Подключение...';
export const playground_connectionerror = (): string => 'Ошибка подключения';
export const playground_connectionlost = (): string => 'Соединение потеряно';
export const playground_listening = (): string => 'Слушаю... Говорите в микрофон';
export const playground_newsession = (): string => 'Новая сессия';
export const playground_nomessages = (): string => 'Введите сообщение, чтобы начать чат';
export const playground_reconnect = (): string => 'Переподключиться';
export const playground_sessiondisconnected = (): string => 'Сессия отключена';
export const playground_sessionended = (): string => 'Сессия завершена';
export const playground_startwebcall = (): string => 'Начните разговор с ассистентом';
export const playground_typemessage = (): string => 'Введите сообщение...';
export const playground_webcall = (): string => 'Голос';
export const settings_account = (): string => 'Профиль';
export const settings_addpaymentmethod = (): string => 'Добавить';
export const settings_addphonenumber = (): string => 'Добавить номер';
export const settings_apikeycreated = (): string => 'API-ключ успешно создан';
export const settings_apikeycreateddesc = (): string => 'Скопируйте API-ключ сейчас. Вы больше не сможете его увидеть!';
export const settings_apikeycreatedtitle = (): string => 'API-ключ создан';
export const settings_apikeydeleted = (): string => 'API-ключ удалён';
export const settings_apikeyexpires = (): string => 'Истекает';
export const settings_apikeyexpiry = (): string => 'Срок действия';
export const settings_apikeylastused = (): string => 'Последнее использование';
export const settings_apikeyname = (): string => 'Название';
export const settings_apikeynameplaceholder = (): string => 'напр., Рабочий ключ';
export const settings_apikeyprefix = (): string => 'Префикс ключа';
export const settings_apikeyrotated = (): string => 'API-ключ успешно обновлён';
export const settings_apikeys = (): string => 'API-ключи';
export const settings_apikeysdesc = (): string =>
	'Управление API-ключами для программного доступа к рабочему пространству.';
export const settings_apikeystitle = (): string => 'API-ключи';
export const settings_avgcost = (): string => 'Средняя стоимость';
export const settings_avgduration = (): string => 'Средняя длительность';
export const settings_backtodashboard = (): string => 'Назад на главную';
export const settings_billing = (): string => 'Оплата';
export const settings_cancel_confirm_action = (): string => 'Подтвердить отмену';
export const settings_cancel_option_immediate = (): string => 'Немедленно';
export const settings_cancel_option_immediate_desc = (): string =>
	'Подписка будет отменена прямо сейчас. Возврат средств за неиспользованный период не предусмотрен.';
export const settings_cancel_option_period_end = (): string => 'В конце периода';
export const settings_cancel_option_period_end_desc = (p: { date: string | number }): string =>
	`Подписка останется активной до ${p.date} — вы сможете использовать её без ограничений.`;
export const settings_cancel_option_period_end_desc_nodate = (): string =>
	'Подписка останется активной до конца текущего расчётного периода.';
export const settings_cancel_when_label = (): string => 'Когда отменить?';
export const settings_cancelatperiodend = (): string => 'Отмена в конце расчётного периода';
export const settings_cancelsubscription = (): string => 'Отменить подписку';
export const settings_capabilities = (): string => 'Возможности';
export const settings_cardexpiry = (): string => 'Действует до';
export const settings_changeplan = (): string => 'Сменить тариф';
export const settings_changeplan_confirm_description = (): string => 'Проверьте новый тариф перед подтверждением.';
export const settings_changeplan_confirm_title = (): string => 'Подтвердить смену тарифа';
export const settings_changeplan_current = (): string => 'Текущий';
export const settings_changeplan_current_label = (): string => 'Сейчас';
export const settings_changeplan_description = (): string =>
	'Выберите новый тариф. При повышении разница спишется сразу, при понижении — зачислится на баланс для следующего продления.';
export const settings_changeplan_narrative_downgrade = (): string =>
	'Неиспользованная часть текущего тарифа зачислится на ваш баланс.';
export const settings_changeplan_narrative_trial = (): string =>
	'После подтверждения вы перейдёте на страницу оплаты. Тариф активируется сразу после списания.';
export const settings_changeplan_narrative_upgrade = (): string => 'Разница будет списана с вашей карты сразу.';
export const settings_changeplan_new_label = (): string => 'Новый';
export const settings_changeplan_select = (): string => 'Перейти';
export const settings_changeplan_success = (): string => 'Тариф изменён';
export const settings_changeplan_title = (): string => 'Сменить тариф';
export const settings_completedcalls = (): string => 'Завершённые звонки';
export const settings_compliance = (): string => 'Соответствие';
export const settings_compliance_actions = (): string => 'Действия по запросу субъекта данных';
export const settings_compliance_actionsdesc = (): string =>
	'Экспортируйте или удалите все данные, связанные с указанным номером телефона.';
export const settings_compliance_callsdeleted = (p: { count: string | number }): string =>
	`Удалено звонков: ${p.count}`;
export const settings_compliance_campaignsscrubbed = (p: { count: string | number }): string =>
	`Очищено кампаний: ${p.count}`;
export const settings_compliance_confirmerase = (): string => 'Удалить безвозвратно';
export const settings_compliance_description = (): string =>
	'Управление запросами на удаление (152-ФЗ ст. 21) и экспорт персональных данных (152-ФЗ ст. 14).';
export const settings_compliance_erasebutton = (): string => 'Удалить данные';
export const settings_compliance_erasecomplete = (p: { count: string | number }): string =>
	`Удалено записей звонков: ${p.count}`;
export const settings_compliance_eraseconfirmdesc = (p: { phone: string | number }): string =>
	`Все данные, связанные с ${p.phone}, будут безвозвратно удалены. Это действие нельзя отменить.`;
export const settings_compliance_eraseconfirmlabel = (p: { phone: string | number }): string =>
	`Введите ${p.phone} для подтверждения`;
export const settings_compliance_eraseconfirmtitle = (): string => 'Подтверждение удаления данных';
export const settings_compliance_erasedesc = (): string =>
	'Безвозвратное удаление всех звонков, записей, транскрипций и ссылок на кампании.';
export const settings_compliance_eraseerror = (): string => 'Не удалось удалить данные';
export const settings_compliance_eraseresult = (): string => 'Удаление успешно завершено';
export const settings_compliance_erasetitle = (): string => 'Удаление данных (152-ФЗ)';
export const settings_compliance_exportbutton = (): string => 'Экспортировать данные';
export const settings_compliance_exportcomplete = (p: { count: string | number }): string =>
	`Экспортировано записей звонков: ${p.count}`;
export const settings_compliance_exportdesc = (): string =>
	'Экспорт всех записей звонков, транскрипций и метаданных в формате JSON.';
export const settings_compliance_exporterror = (): string => 'Не удалось экспортировать данные';
export const settings_compliance_exporttitle = (): string => 'Экспорт данных (152-ФЗ)';
export const settings_compliance_nodatafound = (): string => 'Данные для этого номера телефона не найдены';
export const settings_compliance_phonehelp = (): string => 'Введите номер телефона субъекта данных в формате E.164';
export const settings_compliance_phonelabel = (): string => 'Номер телефона';
export const settings_compliance_recordingsdeleted = (p: { count: string | number }): string =>
	`Удалено записей: ${p.count}`;
export const settings_compliance_search = (): string => 'Поиск';
export const settings_compliance_searcherror = (): string => 'Не удалось выполнить поиск данных';
export const settings_compliance_searchresult = (p: { count: string | number; phone: string | number }): string =>
	`Найдено звонков: ${p.count} для ${p.phone}`;
export const settings_compliance_title = (): string => 'Соответствие 152-ФЗ';
export const settings_confirmcancelsubscription = (): string => 'Вы уверены, что хотите отменить подписку?';
export const settings_confirmdeleteapikey = (): string =>
	'Вы уверены, что хотите удалить этот API-ключ? Это действие нельзя отменить.';
export const settings_confirmdeletepaymentmethod = (): string => 'Вы уверены, что хотите удалить этот способ оплаты?';
export const settings_confirmnewpassword = (): string => 'Подтвердите новый пароль';
export const settings_confirmremovemember = (p: { email: string | number }): string =>
	`Вы уверены, что хотите удалить ${p.email} из этого рабочего пространства?`;
export const settings_confirmrotateapikey = (): string =>
	'Вы уверены, что хотите обновить этот API-ключ? Старый ключ перестанет работать немедленно.';
export const settings_createapikey = (): string => 'Создать API-ключ';
export const settings_createinvite = (): string => 'Создать приглашение';
export const settings_createlink = (): string => 'Создать ссылку';
export const settings_currentplan = (): string => 'Текущий тариф';
export const settings_currentplandesc = (): string => 'Ваша подписка и платёжные данные.';
export const settings_dangerzone = (): string => 'Опасная зона';
export const settings_day = (): string => 'день';
export const settings_defaultmethod = (): string => 'По умолчанию';
export const settings_deleteaccount = (): string => 'Удалить профиль';
export const settings_deleteaccountdescription = (): string =>
	'Безвозвратно удалить ваш профиль и все связанные данные.';
export const settings_deleteaccountwarning = (): string =>
	'Это действие необратимо. Введите вашу электронную почту для подтверждения.';
export const settings_deleteapikey_title = (): string => 'Удалить API-ключ';
export const settings_deletemethod = (): string => 'Удалить';
export const settings_deletephonenumber = (): string => 'Удалить номер телефона';
export const settings_deletephonenumberconfirm = (): string =>
	'Вы уверены, что хотите удалить этот номер телефона? Это действие нельзя отменить.';
export const settings_editphonenumber = (): string => 'Редактировать номер телефона';
export const settings_emailupdated = (): string => 'Электронная почта успешно обновлена';
export const settings_errorcalls = (): string => 'Звонки с ошибками';
export const settings_friendlyname = (): string => 'Название';
export const settings_friendlynameplaceholder = (): string => 'напр., Основной номер поддержки';
export const settings_inboundassistant = (): string => 'Входящий ассистент';
export const settings_inboundassistanthint = (): string =>
	'Входящие звонки на этот номер будут обработаны выбранным ассистентом.';
export const settings_includedminutes = (): string => 'Включённые минуты';
export const settings_invitecode = (): string => 'Код';
export const settings_invitecoderequired = (): string =>
	'Для присоединения к рабочему пространству необходим код приглашения';
export const settings_invitecreated = (): string => 'Ссылка-приглашение создана';
export const settings_invitedeleted = (): string => 'Приглашение удалено';
export const settings_inviteemail = (): string => 'Адрес электронной почты';
export const settings_inviteemaildesc = (): string =>
	'Мы отправим письмо со ссылкой-приглашением. Оставьте пустым, чтобы просто создать ссылку для отправки.';
export const settings_inviteemailplaceholder = (): string => 'коллега@компания.ru';
export const settings_inviteexpires = (): string => 'Истекает';
export const settings_inviteexpiry = (): string => 'Действует';
export const settings_invitelink = (): string => 'Ссылка-приглашение';
export const settings_invitemaxuses = (): string => 'Макс. использований';
export const settings_inviteready = (): string => 'Приглашение создано!';
export const settings_invitereadydesc = (): string =>
	'Поделитесь этой ссылкой с участником команды, чтобы предоставить ему доступ.';
export const settings_inviterole = (): string => 'Роль';
export const settings_invites = (): string => 'Приглашения';
export const settings_invitesdesc = (): string =>
	'Создавайте ссылки-приглашения для добавления новых участников в рабочее пространство.';
export const settings_invitesenttoemail = (p: { email: string | number }): string =>
	`Приглашение отправлено на ${p.email}`;
export const settings_invitestitle = (): string => 'Приглашения в рабочее пространство';
export const settings_inviteteammember = (): string => 'Пригласить участника команды';
export const settings_inviteuses = (): string => 'Использований';
export const settings_joinedworkspace = (): string =>
	'Вы успешно присоединились к рабочему пространству! Перенаправление...';
export const settings_joiningworkspace = (): string => 'Присоединение к рабочему пространству...';
export const settings_joinworkspacedesc = (): string =>
	'Вас пригласили присоединиться к командному рабочему пространству.';
export const settings_joinworkspacetitle = (): string => 'Присоединиться к рабочему пространству';
export const settings_legal_address = (): string => 'Юридический адрес';
export const settings_legal_address_placeholder = (): string => 'ул. Примерная, д. 1, г. Москва, 123456';
export const settings_legal_contact_email = (): string => 'Электронная почта';
export const settings_legal_contact_email_placeholder = (): string => 'billing@company.ru';
export const settings_legal_contact_name = (): string => 'Контактное лицо';
export const settings_legal_contact_name_placeholder = (): string => 'Иванов И. И.';
export const settings_legal_contact_phone = (): string => 'Номер телефона';
export const settings_legal_entity_name = (): string => 'Полное наименование';
export const settings_legal_entity_name_placeholder = (): string => 'ООО «Пример»';
export const settings_legal_form = (): string => 'Организационно-правовая форма';
export const settings_legal_form_ip = (): string => 'ИП';
export const settings_legal_form_jsc = (): string => 'АО / ПАО';
export const settings_legal_form_llc = (): string => 'ООО';
export const settings_legal_form_nonprofit = (): string => 'НКО / АНО / фонд';
export const settings_legal_form_required = (): string => 'Выберите организационно-правовую форму';
export const settings_legal_inn = (): string => 'ИНН';
export const settings_legal_inn_hint_ip = (): string => '12 цифр — личный ИНН индивидуального предпринимателя';
export const settings_legal_inn_hint_yul = (): string => '10 цифр — ИНН юридического лица';
export const settings_legal_invoice_request_confirm = (): string =>
	'Передать реквизиты в бухгалтерию? Мы выставим счёт в T-Bank и пришлём его на указанную почту — обычно в течение одного рабочего дня.';
export const settings_legal_invoice_request_failed = (): string => 'Не удалось отправить запрос. Попробуйте ещё раз.';
export const settings_legal_invoice_request_success = (): string =>
	'Запрос отправлен — мы пришлём счёт на указанную почту.';
export const settings_legal_kpp = (): string => 'КПП';
export const settings_legal_kpp_hint = (): string => '9 цифр — код причины постановки на учёт';
export const settings_legal_ogrn = (): string => 'ОГРН / ОГРНИП';
export const settings_legal_ogrn_hint_ip = (): string => '15 цифр — ОГРНИП индивидуального предпринимателя';
export const settings_legal_ogrn_hint_yul = (): string => '13 цифр — основной государственный регистрационный номер';
export const settings_legal_profile_description = (): string =>
	'Укажите реквизиты вашей компании, чтобы оплачивать подписку по безналу через расчётный счёт. Мы выставим счёт в T-Bank Бизнес и активируем подписку после поступления платежа.';
export const settings_legal_profile_save_failed = (): string =>
	'Не удалось сохранить реквизиты. Проверьте поля и попробуйте ещё раз.';
export const settings_legal_profile_saved = (): string => 'Реквизиты сохранены';
export const settings_legal_profile_title = (): string => 'Безналичный расчёт';
export const settings_legal_request_invoice = (): string => 'Запросить счёт';
export const settings_legal_requires_owner = (): string =>
	'Только владелец рабочего пространства может редактировать реквизиты и запрашивать счета.';
export const settings_legal_status_draft = (): string => 'Черновик';
export const settings_legal_status_invoice_requested = (): string => 'Счёт запрошен';
export const settings_legal_status_invoiced = (): string => 'Счёт выставлен';
export const settings_legal_status_paid = (): string => 'Оплачено';
export const settings_memberemail = (): string => 'Электронная почта';
export const settings_memberjoined = (): string => 'Присоединился';
export const settings_memberremoved = (): string => 'Участник удалён из рабочего пространства';
export const settings_memberrole = (): string => 'Роль';
export const settings_memberroleupdated = (): string => 'Роль участника обновлена';
export const settings_members = (): string => 'Участники';
export const settings_never = (): string => 'Никогда';
export const settings_newpassword = (): string => 'Новый пароль';
export const settings_noapikeys = (): string => 'API-ключей пока нет';
export const settings_noapikeysdesc = (): string =>
	'Создайте API-ключ для программного доступа к рабочему пространству.';
export const settings_noassistant = (): string => 'Без ассистента (ручная маршрутизация)';
export const settings_noexpiry = (): string => 'Без срока действия';
export const settings_noinvitecode = (): string =>
	'Код приглашения не указан. Используйте действительную ссылку-приглашение.';
export const settings_noinvites = (): string => 'Нет активных приглашений';
export const settings_noinvitesdesc = (): string => 'Создайте ссылку-приглашение для добавления участников команды.';
export const settings_nomembers = (): string => 'Участников команды пока нет';
export const settings_nopaymentmethod = (): string => 'Способ оплаты не указан';
export const settings_nopayments = (): string => 'Платежей пока нет';
export const settings_nophonenumbers = (): string => 'Номеров телефонов пока нет';
export const settings_nophonenumbersdescempty = (): string =>
	'Добавьте номер телефона для входящих и исходящих звонков. Номера можно привязать к конкретным ассистентам для автоматической маршрутизации.';
export const settings_nosubscription = (): string => 'Нет активной подписки';
export const settings_nosubscriptiondesc = (): string =>
	'Выберите тариф, чтобы начать использовать голосового ассистента.';
export const settings_notconfigured = (): string => 'Не настроено';
export const settings_notifications = (): string => 'Уведомления';
export const settings_notifications_description = (): string =>
	'Выберите, как вы хотите получать персональные уведомления. Электронная почта доступна всегда; для Telegram и MAX нужно один раз запустить нашего бота в мессенджере.';
export const settings_notifications_disable = (): string => 'Отключить';
export const settings_notifications_disable_failed = (): string => 'Не удалось отключить канал. Попробуйте ещё раз.';
export const settings_notifications_disabled_toast = (): string => 'Канал отключён';
export const settings_notifications_enroll = (): string => 'Подключить';
export const settings_notifications_enroll_failed = (): string => 'Не удалось начать подключение. Попробуйте ещё раз.';
export const settings_notifications_load_failed = (): string => 'Не удалось загрузить каналы уведомлений.';
export const settings_notifications_open_bot = (): string => 'Открыть бота';
export const settings_notifications_pending_instructions = (p: { kind: string | number }): string =>
	`Откройте ссылку ниже в ${p.kind} и запустите бота — мы определим подключение автоматически.`;
export const settings_notifications_status_active = (): string => 'Активно';
export const settings_notifications_status_disabled = (): string => 'Не подключено';
export const settings_notifications_status_error = (): string => 'Ошибка';
export const settings_notifications_status_pending = (): string => 'Ждём подтверждения';
export const settings_notifications_title = (): string => 'Личные каналы уведомлений';
export const settings_nousagedata = (): string => 'Данных об использовании пока нет';
export const settings_nousagedatadesc = (): string =>
	'Начните совершать звонки, чтобы увидеть статистику использования.';
export const settings_overagerate = (): string => 'Стоимость дополнительной минуты';
export const settings_passwordmismatch = (): string => 'Пароли не совпадают';
export const settings_passwordupdated = (): string => 'Пароль успешно обновлён';
export const settings_paymentamount = (): string => 'Сумма';
export const settings_paymentdate = (): string => 'Дата';
export const settings_paymenthistory = (): string => 'История операций';
export const settings_paymenthistorydesc = (): string => 'Ваши недавние платежи и счета.';
export const settings_paymentmethod = (): string => 'Онлайн-оплата';
export const settings_paymentmethoddesc = (): string =>
	'Сохранённые карты для автоматических списаний и ручных пополнений.';
export const settings_paymentpurpose = (): string => 'Назначение';
export const settings_paymentpurpose_subscription = (): string => 'Оплата тарифа';
export const settings_paymentpurpose_topup = (): string => 'Пополнение баланса';
export const settings_paymentstatus = (): string => 'Статус';
export const settings_perminute = (): string => '/мин';
export const settings_permonth = (): string => '/мес';
export const settings_phonebyoc_advanced = (): string => 'Дополнительно';
export const settings_phonebyoc_authhint = (): string =>
	'Заполните оба поля или оставьте оба пустыми (для авторизации по IP).';
export const settings_phonebyoc_connect = (): string => 'Подключить SIP-транк';
export const settings_phonebyoc_connecting = (): string => 'Подключение…';
export const settings_phonebyoc_descshort = (): string =>
	'Используйте свой существующий номер у любого оператора — мы регистрируем его SIP-транк у себя без переноса.';
export const settings_phonebyoc_intro = (): string =>
	'Подключите SIP-транк своего оператора (МТС, Билайн, Мегафон, Ростелеком, корпоративная АТС) — звонки на ваш существующий номер будут поступать ассистенту без смены номера.';
export const settings_phonebyoc_lasttested = (p: { value: string | number }): string =>
	`Последняя проверка: ${p.value}`;
export const settings_phonebyoc_neverTested = (): string => 'Проверка не выполнялась';
export const settings_phonebyoc_outboundproxy = (): string => 'Исходящий прокси';
export const settings_phonebyoc_outboundproxyhint = (): string =>
	'Заполните, только если оператор требует отдельный proxy-сервер (редко).';
export const settings_phonebyoc_outboundproxyplaceholder = (): string => 'proxy.example.com:5060';
export const settings_phonebyoc_password = (): string => 'Пароль SIP';
export const settings_phonebyoc_passwordplaceholder = (): string => '••••••••';
export const settings_phonebyoc_phonenumber = (): string => 'Ваш существующий номер';
export const settings_phonebyoc_phonenumberhint = (): string =>
	'Тот же номер, который вы используете в рекламе и на сайте — мы свяжем его с ассистентом через SIP.';
export const settings_phonebyoc_registerrequired = (): string => 'SIP-регистрация (REGISTER)';
export const settings_phonebyoc_registerrequiredhint = (): string =>
	'Большинство операторов требуют регистрации. Отключите для статичных пиров.';
export const settings_phonebyoc_retest = (): string => 'Проверить';
export const settings_phonebyoc_retesting = (): string => 'Проверка…';
export const settings_phonebyoc_retry = (): string => 'Повторить';
export const settings_phonebyoc_retrying = (): string => 'Повторное подключение…';
export const settings_phonebyoc_rotate_password = (): string => 'Обновить SIP-пароль';
export const settings_phonebyoc_rotate_password_short = (): string => 'Пароль';
export const settings_phonebyoc_rotate_password_hint = (): string =>
	'Новый пароль будет зашифрован, транк автоматически переподключится с новыми данными.';
export const settings_phonebyoc_rotate_password_newvalue = (): string => 'Новый SIP-пароль';
export const settings_phonebyoc_rotating_password = (): string => 'Обновление…';
export const settings_phonebyoc_sectionauth = (): string => 'Учётные данные SIP';
export const settings_phonebyoc_sectionidentity = (): string => 'Номер и SIP-сервер';
export const settings_phonebyoc_sectionprefs = (): string => 'Настройки маршрутизации';
export const settings_phonebyoc_sipuri = (): string => 'SIP URI оператора';
export const settings_phonebyoc_sipurihint = (): string =>
	'Адрес SIP-сервера в формате sip:host:port. У вашего оператора это указано в документации SIP-транка.';
export const settings_phonebyoc_sipuriplaceholder = (): string => 'sip:trunk.mts.ru:5060';
export const settings_phonebyoc_testfailed = (p: { reason: string | number }): string =>
	`Проверка не прошла: ${p.reason}`;
export const settings_phonebyoc_testsucceeded = (): string => 'Проверка пройдена';
export const settings_phonebyoc_title = (): string => 'Подключить свой номер';
export const settings_phonebyoc_transport = (): string => 'Транспорт';
export const settings_phonebyoc_transporthint = (): string =>
	'UDP подходит большинству операторов. TLS — для требовательных к безопасности конфигураций.';
export const settings_phonebyoc_username = (): string => 'Логин SIP';
export const settings_phonebyoc_usernameplaceholder = (): string => 'логин в учётной записи у оператора';
export const settings_phonebyoc_validation_e164 = (): string => 'Номер должен быть в формате E.164 (начинаться с +).';
export const settings_phonebyoc_validation_sipuri = (): string =>
	'SIP URI должен начинаться с sip: или sips: и содержать корректный хост.';
export const settings_phonerental_billing_note = (): string =>
	'Списание ежемесячно с баланса по нашей закупочной цене. Минуты тарифа на номер не расходуются — оплата только с баланса.';
export const settings_phonerental_category = (): string => 'Категория номера';
export const settings_phonerental_category_placeholder = (): string => 'Выберите категорию';
export const settings_phonerental_confirm = (p: { amount: string | number }): string => `Подключить за ${p.amount} ₽`;
export const settings_phonerental_costlabel = (): string => 'Ежемесячная плата';
export const settings_phonerental_costvalue = (p: { monthly: string | number }): string => `${p.monthly} ₽/мес`;
export const settings_phonerental_descshort = (): string =>
	'У вас нет своего номера? Закажем новый российский номер у оператора — городской, мобильный или 8-800.';
export const settings_phonerental_intro = (): string =>
	'Подключим новый номер у Voximplant — он будет отвечать на звонки сразу же. Подходит, если у вас ещё нет номера или вам нужен дополнительный.';
export const settings_phonerental_loading = (): string => 'Загружаем доступные категории…';
export const settings_phonerental_loading_regions = (): string => 'Загружаем регионы…';
export const settings_phonerental_region = (): string => 'Регион';
export const settings_phonerental_region_placeholder = (): string => 'Выберите регион';
export const settings_phonerental_renting = (): string => 'Подключаем номер…';
export const settings_phonerental_setuplabel = (): string => 'Активация (разовая)';
export const settings_phonerental_title = (): string => 'Заказать новый облачный номер';
export const settings_phonefwd_attaching = (): string => 'Подключаем номер-приёмник…';
export const settings_phonefwd_confirm = (p: { amount: string | number }): string => `Подключить за ${p.amount} ₽`;
export const settings_phonefwd_copied = (): string => 'Код скопирован';
export const settings_phonefwd_copy_dialcode = (): string => 'Скопировать код';
export const settings_phonefwd_copy_failed = (): string => 'Не удалось скопировать. Перепишите код вручную.';
export const settings_phonefwd_descshort = (): string =>
	'У вас уже есть номер у оператора — настройте переадресацию на наш номер-приёмник, и ассистент начнёт отвечать на входящие звонки.';
export const settings_phonefwd_instructions_carriers = (): string =>
	'Команда работает у МТС, Билайн, Мегафон, Tele2 и Yota. У других операторов — найдите безусловную переадресацию (Call Forward Unconditional) в личном кабинете или в инструкциях оператора.';
export const settings_phonefwd_instructions_step1 = (): string =>
	'1. Наберите команду на телефоне с маркетинговым номером';
export const settings_phonefwd_instructions_step1_detail = (): string =>
	'Это включит безусловную переадресацию всех входящих звонков на номер-приёмник.';
export const settings_phonefwd_instructions_step2 = (): string => '2. Сделайте контрольный звонок';
export const settings_phonefwd_instructions_step2_detail = (p: { marketed: string | number }): string =>
	`Позвоните на ${p.marketed} с другого телефона — должен ответить ваш ассистент. Если этого не произошло, проверьте, что переадресация активна (команда **#21# показывает текущее состояние).`;
export const settings_phonefwd_instructions_success = (p: {
	marketed: string | number;
	receiver: string | number;
}): string =>
	`Номер-приёмник ${p.receiver} подключён. Осталось настроить переадресацию с ${p.marketed} — после этого ассистент начнёт принимать звонки.`;
export const settings_phonefwd_instructions_title = (): string => 'Настройте переадресацию у оператора';
export const settings_phonefwd_intro = (): string =>
	'Мы выдадим номер-приёмник у Voximplant, вы один раз настроите переадресацию у своего оператора командой типа **21*<наш-номер>#. Звонки на ваш номер начнут отвечать ассистентом — переносить номер не нужно.';
export const settings_phonefwd_marketed_hint = (): string =>
	'Тот номер, который видят ваши клиенты — мы только переадресуем входящие на наш номер-приёмник.';
export const settings_phonefwd_marketed_label = (): string => 'Ваш существующий номер у оператора';
export const settings_phonefwd_postattach_hint = (): string =>
	'После подключения покажем код для безусловной переадресации у вашего оператора. Звонки начнут поступать ассистенту сразу после её настройки.';
export const settings_phonefwd_receiver_category = (): string => 'Категория номера-приёмника';
export const settings_phonefwd_receiver_category_hint = (): string =>
	'Это технический номер, на который оператор будет пересылать звонки. По умолчанию мобильный — самый дешёвый.';
export const settings_phonefwd_receiver_region = (): string => 'Регион номера-приёмника';
export const settings_phonefwd_title = (): string => 'Подключить через переадресацию';
export const settings_phonefwd_via = (p: { receiver: string | number }): string => `→ ${p.receiver}`;
export const settings_phonenumber = (): string => 'Номер телефона';
export const settings_phonenumber_addbyoc = (): string => 'Свой SIP-транк';
export const settings_phonenumber_addforwarding = (): string => 'Переадресация с моего номера';
export const settings_phonenumber_addrented = (): string => 'Новый облачный номер';
export const settings_phonenumber_chooseflow_title = (): string => 'Выберите способ подключения';
export const settings_phonenumber_source = (): string => 'Источник';
export const settings_phonenumber_status_active = (): string => 'Активен';
export const settings_phonenumber_status_failed = (): string => 'Ошибка';
export const settings_phonenumber_status_pending = (): string => 'В ожидании';
export const settings_phonenumber_status_provisioning = (): string => 'Подключение';
export const settings_phonenumber_status_released = (): string => 'Отключён';
export const settings_phonenumber_status_releasing = (): string => 'Отключение';
export const settings_phonenumber_status_suspended = (): string => 'Приостановлен';
export const settings_phonenumbers = (): string => 'Номера телефонов';
export const settings_phonenumbersdesc = (): string =>
	'Управление номерами телефонов для входящих и исходящих звонков.';
export const settings_phonenumberstitle = (): string => 'Номера телефонов';
export const settings_remove = (): string => 'Удалить';
export const settings_renews_on = (p: { date: string | number }): string => `Продление ${p.date}`;
export const settings_role_admin = (): string => 'Администратор';
export const settings_role_member = (): string => 'Участник';
export const settings_role_owner = (): string => 'Владелец';
export const settings_role_viewer = (): string => 'Наблюдатель';
export const settings_rotate = (): string => 'Обновить';
export const settings_rotateapikey_title = (): string => 'Обновить API-ключ';
export const settings_sendinvite = (): string => 'Отправить приглашение';
export const settings_signintojoin = (): string => 'Войдите или создайте профиль, чтобы принять приглашение';
export const settings_smsmessages = (): string => 'SMS-сообщения';
export const settings_smsmessageshint = (): string => 'Включить SMS-сообщения.';
export const settings_subtitle = (): string => 'Управление профилем и настройками рабочего пространства.';
export const settings_successrate = (): string => 'Процент успеха';
export const settings_team = (): string => 'Команда';
export const settings_teammembers = (): string => 'Участники команды';
export const settings_teammembersdesc = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} участник в вашем рабочем пространстве.`,
		few: `${p.count} участника в вашем рабочем пространстве.`,
		many: `${p.count} участников в вашем рабочем пространстве.`,
		other: `${p.count} участников в вашем рабочем пространстве.`
	});
export const settings_testcallnumber = (): string => 'Номер для тестовых звонков';
export const settings_testcallnumberdesc = (): string => 'Ваш личный номер телефона для тестирования ассистентов.';
export const settings_testcallnumberhint = (): string =>
	'Введите номер телефона, на который вы хотите получать тестовые звонки (напр., +7 999 123 4567)';
export const settings_testcallnumberupdated = (): string => 'Номер для тестовых звонков обновлён';
export const settings_title = (): string => 'Настройки';
export const settings_totalcalls = (): string => 'Всего звонков';
export const settings_totalcost = (): string => 'Общая стоимость';
export const settings_totalduration = (): string => 'Общая длительность';
export const settings_trial_remaining = (): string => 'Осталось минут';
export const settings_tryagain = (): string => 'Попробовать снова';
export const settings_typedelete = (p: { email: string }): string => `Введите ${p.email} для подтверждения`;
export const settings_unknownassistant = (): string => 'Неизвестный ассистент';
export const settings_unlimited = (): string => 'Без ограничений';
export const settings_updateemail = (): string => 'Обновить почту';
export const settings_updateemaildesc = (): string => 'Изменить адрес электронной почты, связанный с вашим профилем.';
export const settings_updatepassword = (): string => 'Обновить пароль';
export const settings_updatepassworddesc = (): string => 'Установить новый пароль для вашего профиля.';
export const settings_usagedetails = (): string => 'Подробности использования';
export const settings_usageoverview = (): string => 'Обзор использования';
export const settings_usageoverviewdesc = (): string => 'Сводка использования за текущий расчётный период.';
export const settings_viewpricing = (): string => 'Посмотреть тарифы';
export const settings_voicecalls = (): string => 'Голосовые звонки';
export const settings_voicecallshint = (): string => 'Включить обработку голосовых звонков.';
export const settings_workspace = (): string => 'Рабочее пространство';
export const settings_workspacedesc = (): string => 'Обновите название вашего рабочего пространства.';
export const settings_workspacename = (): string => 'Название рабочего пространства';
export const settings_workspaceupdated = (): string => 'Рабочее пространство успешно обновлено';
export const settings_year = (): string => 'год';
export const settings_you = (): string => 'Вы';
export const time_days = (): string => 'дней';
export const toasts_assistantcloned = (): string => 'Ассистент успешно клонирован';
export const toasts_assistantcreated = (): string => 'Ассистент успешно добавлен';
export const toasts_assistantdeleted = (): string => 'Ассистент успешно удалён';
export const toasts_assistantupdated = (): string => 'Ассистент успешно обновлён';
export const toasts_callcancelled = (): string => 'Звонок успешно отменён';
export const toasts_callhungup = (): string => 'Звонок успешно завершён';
export const toasts_callinitiated = (): string => 'Звонок запущен';
export const toasts_callsexported = (): string => 'Звонки успешно экспортированы';
export const toasts_campaigncloned = (): string => 'Кампания успешно клонирована';
export const toasts_campaigncreated = (): string => 'Кампания успешно создана';
export const toasts_campaigndeleted = (): string => 'Кампания удалена';
export const toasts_campaignpaused = (): string => 'Кампания приостановлена';
export const toasts_campaignrerun = (): string => 'Кампания сброшена для повторного запуска';
export const toasts_campaignstarted = (): string => 'Кампания запущена';
export const toasts_campaignstopped = (): string => 'Кампания остановлена';
export const toasts_campaignupdated = (): string => 'Кампания успешно обновлена';
export const toasts_copied = (): string => 'Скопировано в буфер обмена';
export const toasts_documentdeleted = (): string => 'Документ успешно удалён';
export const toasts_documentfailed = (p: { name: string | number }): string => `Не удалось обработать ${p.name}`;
export const toasts_documentready = (p: { name: string | number }): string => `${p.name} готов`;
export const toasts_documentsuploaded = (p: { count: string | number; label: string | number }): string =>
	`Загружено: ${p.count} ${p.label}`;
export const toasts_pagedeleted = (): string => 'Страница успешно удалена';
export const toasts_pagerefreshstarted = (): string => 'Обновление страницы начато';
export const toasts_pageupdated = (): string => 'Страница успешно обновлена';
export const toasts_phonenumberrented = (): string => 'Номер подключён и активен';
export const toasts_phonenumberdeleted = (): string => 'Номер телефона успешно удалён';
export const toasts_phonenumberupdated = (): string => 'Номер телефона успешно обновлён';
export const toasts_sipattached = (): string => 'SIP-транк подключён, номер активирован';
export const toasts_sipattached_pending = (): string => 'Запрос на подключение принят — проверяем регистрацию';
export const toasts_sipattachfailed_title = (): string => 'Подключение не удалось';
export const toasts_sippasswordrotated = (): string => 'SIP-пароль обновлён, транк переподключён';
export const toasts_sipretried_active = (): string => 'Транк успешно переподключён';
export const toasts_sipretried_failed = (): string => 'Повторное подключение не прошло';
export const toasts_recordingdownloaded = (): string => 'Запись успешно скачана';
export const toasts_transcriptdownloaded = (): string => 'Транскрипция успешно скачана';
export const toasts_uploadfaileddetails = (p: {
	count: string | number;
	label: string | number;
	names: string | number;
}): string => `Ошибка загрузки (${p.count} ${p.label}): ${p.names}`;
export const toasts_websitecrawlcomplete = (p: { count: string | number }): string =>
	`Сайт прочитан — изучено страниц: ${p.count}`;
export const toasts_websitecrawlfailed = (): string => 'Не удалось прочитать сайт';
export const toasts_websitecrawlstarted = (): string => 'Повторное чтение начато';
export const toasts_websitecreated = (): string => 'Сайт добавлен — чтение начато';
export const toasts_websitedeleted = (): string => 'Сайт успешно удалён';
export const trial_banner_atcap_body = (): string =>
	'Вы использовали все включённые минуты. Оформите подписку, чтобы возобновить звонки.';
export const trial_banner_atcap_heading = (): string => 'Пробный период исчерпан';
export const trial_banner_cta_subscribe = (): string => 'Оформить подписку';
export const trial_banner_dismiss = (): string => 'Скрыть';
export const trial_banner_ending_body = (p: { included: string | number; remaining: string | number }): string =>
	`Осталось ${p.remaining} из ${p.included} минут. Оформите подписку, чтобы продолжить без перерыва.`;
export const trial_banner_ending_heading = (): string => 'Пробный период скоро закончится';
export const website_about_founder1_bio = (): string =>
	'Я отвечаю за то, чтобы ИИ аллоя решал проблемы вашего бизнеса, а не оставался просто красивой демкой. Вы хотите обсудить партнерство, посчитать окупаемость или предложить идею?';
export const website_about_founder1_name = (): string => 'Покаташкин Евгений';
export const website_about_founder1_role = (): string => 'Сооснователь и CEO';
export const website_about_founder2_bio = (): string =>
	'А я отвечаю за миллисекунды задержки, надежность и качество ИИ аллоя, чтобы ваш бизнес эффективно обрабатывал звонки. У вас есть вопросы по API, безопасности данных или интеграциям?';
export const website_about_founder2_name = (): string => 'Саутин Евгений';
export const website_about_founder2_role = (): string => 'Сооснователь и CTO';
export const website_about_founders_title = (): string => 'Люди за этим проектом.';
export const website_about_hero_subtitle = (): string => 'Два основателя. Без венчурного финансирования.';
export const website_about_hero_title = (): string => 'За этим — опыт и результаты.';
export const website_about_location_description = (): string =>
	'Мы — московская компания, работающая на российском рынке. Все данные хранятся на серверах в России.';
export const website_about_location_title = (): string => 'Штаб-квартира в Москве.';
export const website_about_meta_description = (): string =>
	'Познакомьтесь с командой, создавшей голосовых ИИ-ассистентов для бизнеса. Миссия: ИИ, который действительно работает по телефону.';
export const website_about_meta_title = (): string => 'О нас · аллоя';
export const website_about_mission_description = (): string =>
	'Любой бизнес должен иметь доступ к голосовому ИИ. Не чат-бот с голосом, а настоящий член команды, который обрабатывает каждый звонок с эмпатией и профессионализмом. Мы создаём ИИ-ассистентов для компаний, которые двигают реальную экономику.';
export const website_about_mission_title = (): string => 'Миссия.';
export const website_about_values_humanity_description = (): string =>
	'Клиенты ненавидят роботов. ИИ аллоя отвечает за долю секунды, понимает эмоции и звучит как ваш лучший администратор.';
export const website_about_values_humanity_title = (): string => 'Человечность.';
export const website_about_values_reliability_description = (): string =>
	'Бизнес не должен зависеть от человеческого фактора. ИИ аллоя не уходит в отпуск, не выгорает и не упускает ни одного звонка.';
export const website_about_values_reliability_title = (): string => 'Безотказность.';
export const website_about_values_simplicity_description = (): string =>
	'Долгие интеграции убивают время. Вы запускаете ИИ-ассистента за 5 минут в пару кликов. Без программистов и консультаций.';
export const website_about_values_simplicity_title = (): string => 'Простота.';
export const website_about_values_title = (): string => 'Во что мы верим.';
export const website_assistants_keyfeatures = (): string => 'Ключевые функции';
export const website_assistants_relatedroles_title = (): string => 'Другие роли.';
export const website_assistants_roles_appointment_aboutdescription = (): string =>
	'Ассистент для записи на приём берёт на себя весь процесс: проверяет доступность, бронирует слоты, отправляет подтверждения и напоминает о неявках. Он интегрируется с вашим календарём и говорит естественно — звонящие часто не понимают, что разговаривают с ИИ.';
export const website_assistants_roles_appointment_abouttitle = (): string => 'Ни одна запись не будет потеряна.';
export const website_assistants_roles_appointment_features_f1 = (): string =>
	'Записывает на приём естественно и синхронизируется с вашим календарём';
export const website_assistants_roles_appointment_features_f2 = (): string =>
	'Перенос и отмена — без лишних сложностей';
export const website_assistants_roles_appointment_features_f3 = (): string =>
	'Автоматически отправляет подтверждения и напоминания';
export const website_assistants_roles_appointment_features_f4 = (): string =>
	'Чёткие результаты: записан, перенесён, отменён или в листе ожидания';
export const website_assistants_roles_appointment_metadescription = (): string =>
	'ИИ-ассистент для записи на приём: бронирование, перенос и подтверждение по телефону. Меньше неявок, ноль затрат на персонал.';
export const website_assistants_roles_appointment_name = (): string => 'Запись на приём';
export const website_assistants_roles_appointment_tagline = (): string =>
	'Записывайте, переносите и подтверждайте приёмы автоматически — без участия человека.';
export const website_assistants_roles_confirmation_aboutdescription = (): string =>
	'Заказы, бронирования, записи на приём — ваш ИИ звонит клиентам, подтверждает детали и обновляет статус в системе. Один и тот же надёжный процесс каждый раз. Меньше отмен, меньше неявок, актуальные данные.';
export const website_assistants_roles_confirmation_abouttitle = (): string =>
	'Подтверждайте заказы и записи — автоматически.';
export const website_assistants_roles_confirmation_features_f1 = (): string =>
	'Подтверждение заказов, бронирований и записей по телефону';
export const website_assistants_roles_confirmation_features_f2 = (): string =>
	'Обнаруживает изменения и обновляет данные на месте';
export const website_assistants_roles_confirmation_features_f3 = (): string =>
	'Автоматическое обновление статуса в CRM или системе бронирования';
export const website_assistants_roles_confirmation_features_f4 = (): string =>
	'Чёткие результаты: подтверждено, отменено, перенесено или требуется перезвон';
export const website_assistants_roles_confirmation_metadescription = (): string =>
	'ИИ-ассистент подтверждения заказов и бронирований по телефону. Подтверждает детали, фиксирует изменения и снижает процент отмен.';
export const website_assistants_roles_confirmation_name = (): string => 'Подтверждение';
export const website_assistants_roles_confirmation_tagline = (): string =>
	'Подтвердите детали. Зафиксируйте изменения. Без ручной работы.';
export const website_assistants_roles_custom_aboutdescription = (): string =>
	'Полный контроль, никаких лишних ограничений. Напишите свои инструкции, выберите голос, задайте правила, определите результаты — и создайте ассистента, который идеально вписывается в ваш рабочий процесс. Для команд, которые точно знают, что им нужно.';
export const website_assistants_roles_custom_abouttitle = (): string => 'Ваши правила, ваш ассистент.';
export const website_assistants_roles_custom_features_f1 = (): string =>
	'Напишите свои инструкции с динамическими переменными';
export const website_assistants_roles_custom_features_f2 = (): string => 'Десятки ИИ-голосов и языков на выбор';
export const website_assistants_roles_custom_features_f3 = (): string =>
	'Тонкая настройка того, как ваш ИИ слушает и отвечает';
export const website_assistants_roles_custom_features_f4 = (): string =>
	'Определите собственные результаты звонков и критерии успеха';
export const website_assistants_roles_custom_metadescription = (): string =>
	'Создайте собственного ИИ-голосового ассистента со своими инструкциями, голосом и результатами. Полный контроль для команд, которые знают, что им нужно.';
export const website_assistants_roles_custom_name = (): string => 'Свой';
export const website_assistants_roles_custom_tagline = (): string => 'Ваши правила. Ваш голос. Ваш процесс.';
export const website_assistants_roles_qualification_aboutdescription = (): string =>
	'Входящие заявки, холодные звонки, рекламный трафик — ваш ИИ задаёт квалифицирующие вопросы, оценивает бюджет и потребности, и мгновенно передаёт горячих клиентов менеджерам. Никаких потерянных заявок и упущенных клиентов.';
export const website_assistants_roles_qualification_abouttitle = (): string =>
	'Отсеивайте нецелевых. Передавайте горячих.';
export const website_assistants_roles_qualification_features_f1 = (): string =>
	'Квалифицирующие сценарии по вашим критериям: бюджет, сроки, потребности';
export const website_assistants_roles_qualification_features_f2 = (): string =>
	'Автоматическая оценка и приоритизация каждого клиента';
export const website_assistants_roles_qualification_features_f3 = (): string =>
	'Мгновенная передача горячих клиентов менеджерам с полным контекстом';
export const website_assistants_roles_qualification_features_f4 = (): string =>
	'Чёткие результаты: квалифицирован, не целевой, требует повторного контакта или перезвон';
export const website_assistants_roles_qualification_metadescription = (): string =>
	'ИИ-ассистент квалификации клиентов по телефону. Оценивает потребности, фильтрует нецелевых, передаёт горячих клиентов менеджерам.';
export const website_assistants_roles_qualification_name = (): string => 'Квалификация клиентов';
export const website_assistants_roles_qualification_tagline = (): string =>
	'Отфильтруйте нецелевых. Передайте горячих. Автоматически.';
export const website_assistants_roles_reactivation_aboutdescription = (): string =>
	'Спящие клиенты, истёкшие подписки, брошенные корзины — ваш ИИ звонит тем, кто давно не возвращался, выясняет причину и предлагает персональные условия возврата. Каждый реактивированный клиент обходится в разы дешевле нового.';
export const website_assistants_roles_reactivation_abouttitle = (): string => 'Верните тех, кто уже вас знает.';
export const website_assistants_roles_reactivation_features_f1 = (): string =>
	'Автоматические кампании по сегментам: неактивные, отток, истёкшие подписки';
export const website_assistants_roles_reactivation_features_f2 = (): string =>
	'Персонализированные предложения на основе истории клиента';
export const website_assistants_roles_reactivation_features_f3 = (): string =>
	'Выявление причин ухода и передача обратной связи в CRM';
export const website_assistants_roles_reactivation_features_f4 = (): string =>
	'Чёткие результаты: реактивирован, отказ, требует повторного контакта или эскалация';
export const website_assistants_roles_reactivation_metadescription = (): string =>
	'ИИ-ассистент реактивации клиентов по телефону. Возвращает спящих клиентов, выясняет причины ухода и предлагает персональные условия.';
export const website_assistants_roles_reactivation_name = (): string => 'Реактивация клиентов';
export const website_assistants_roles_reactivation_tagline = (): string =>
	'Верните ушедших клиентов. Дешевле, чем искать новых.';
export const website_assistants_roles_reminder_aboutdescription = (): string =>
	'Ваш ИИ звонит людям до того, как они забудут. Предстоящие приёмы, просроченные платежи, важные сроки — он напоминает естественно, обрабатывает возражения и переносит запись на месте. Неявок меньше. Просрочек меньше. Ваша команда не делает ничего.';
export const website_assistants_roles_reminder_abouttitle = (): string => 'Сократите неявки и просрочки.';
export const website_assistants_roles_reminder_features_f1 = (): string =>
	'Запланируйте исходящие кампании и пусть они работают';
export const website_assistants_roles_reminder_features_f2 = (): string => 'Переносы и отмены обрабатываются на месте';
export const website_assistants_roles_reminder_features_f3 = (): string =>
	'Автоматически перезванивает, если никто не берёт трубку';
export const website_assistants_roles_reminder_features_f4 = (): string =>
	'Чёткие результаты: подтверждено, перенесено, отказ или оставлено голосовое сообщение';
export const website_assistants_roles_reminder_metadescription = (): string =>
	'ИИ-ассистент для напоминаний, который звонит людям до того, как они забудут. Меньше неявок, меньше просрочек, ноль усилий.';
export const website_assistants_roles_reminder_name = (): string => 'Напоминания';
export const website_assistants_roles_reminder_tagline = (): string =>
	'Меньше неявок. Меньше просрочек. Ноль усилий с вашей стороны.';
export const website_assistants_roles_sales_aboutdescription = (): string =>
	'Входящие или исходящие — ваш ИИ квалифицирует каждого клиента, презентует ваш продукт, обрабатывает возражения и бронирует демо. Ни один клиент не остынет, пока ваша команда на совещании. Ни одна возможность не будет упущена в нерабочее время.';
export const website_assistants_roles_sales_abouttitle = (): string =>
	'Каждый клиент получает вашу лучшую презентацию.';
export const website_assistants_roles_sales_features_f1 = (): string =>
	'Квалификация клиентов по вашим собственным правилам скоринга';
export const website_assistants_roles_sales_features_f2 = (): string =>
	'Обработка возражений с ответами, которые вы определяете';
export const website_assistants_roles_sales_features_f3 = (): string =>
	'Бронирование демо и встреч прямо в ваш календарь';
export const website_assistants_roles_sales_features_f4 = (): string =>
	'Чёткие результаты: квалифицирован, не подходит, демо забронировано или нужен повторный контакт';
export const website_assistants_roles_sales_metadescription = (): string =>
	'ИИ-ассистент по продажам, который квалифицирует клиентов, презентует ваш продукт и бронирует демо — 24/7. Каждый клиент получает вашу лучшую презентацию.';
export const website_assistants_roles_sales_name = (): string => 'Продажи';
export const website_assistants_roles_sales_tagline = (): string =>
	'Каждый клиент получает вашу лучшую презентацию — даже в 3 часа ночи.';
export const website_assistants_roles_satisfaction_aboutdescription = (): string =>
	'Ассистент удовлетворённости проводит опросы после взаимодействия по телефону — собирает NPS-баллы, оценки CSAT и открытую обратную связь в естественном разговоре. Люди делятся большим, когда разговаривают, чем когда кликают, поэтому вы получаете более глубокие выводы.';
export const website_assistants_roles_satisfaction_abouttitle = (): string => 'Настоящая обратная связь, а не галочки.';
export const website_assistants_roles_satisfaction_features_f1 = (): string =>
	'NPS и CSAT-опросы, которые звучат как настоящие разговоры';
export const website_assistants_roles_satisfaction_features_f2 = (): string =>
	'Сбор открытой обратной связи с анализом настроения';
export const website_assistants_roles_satisfaction_features_f3 = (): string =>
	'Недовольные клиенты автоматически эскалируются';
export const website_assistants_roles_satisfaction_features_f4 = (): string =>
	'Чёткие результаты: промоутер, нейтральный, критик или эскалировано';
export const website_assistants_roles_satisfaction_metadescription = (): string =>
	'ИИ-ассистент удовлетворённости, который звонит клиентам и спрашивает, как дела. Настоящие разговоры, настоящая обратная связь — не просто галочки.';
export const website_assistants_roles_satisfaction_name = (): string => 'Удовлетворённость';
export const website_assistants_roles_satisfaction_tagline = (): string =>
	'Узнавайте, что на самом деле думают ваши клиенты — просто спросив их.';
export const website_assistants_roles_support_aboutdescription = (): string =>
	'Ассистент поддержки обрабатывает обращения первой линии 24/7. Он отвечает на частые вопросы из вашей базы знаний, пошагово устраняет типичные проблемы и интеллектуально маршрутизирует сложные случаи на нужного специалиста — с полным контекстом.';
export const website_assistants_roles_support_abouttitle = (): string => 'Первая линия поддержки, которая не спит.';
export const website_assistants_roles_support_features_f1 = (): string =>
	'Ответы из вашей базы знаний в реальном времени';
export const website_assistants_roles_support_features_f2 = (): string =>
	'Пошаговое устранение неполадок вместе со звонящим';
export const website_assistants_roles_support_features_f3 = (): string =>
	'Эскалация на людей с полным контекстом — без повторений';
export const website_assistants_roles_support_features_f4 = (): string =>
	'Чёткие результаты: решено, эскалировано, перезвон запланирован или информация отправлена';
export const website_assistants_roles_support_metadescription = (): string =>
	'ИИ-ассистент поддержки, который отвечает на вопросы, решает проблемы и маршрутизирует остальное. 24/7, на любом языке.';
export const website_assistants_roles_support_name = (): string => 'Поддержка';
export const website_assistants_roles_support_tagline = (): string =>
	'Отвечайте на вопросы, устраняйте проблемы и маршрутизируйте сложные случаи — 24/7.';
export const website_contacts_email = (): string => 'info@alloya.ru';
export const website_contacts_form_email_label = (): string => 'Ваша почта';
export const website_contacts_form_email_placeholder = (): string => 'you@company.ru';
export const website_contacts_form_error = (): string =>
	'Не удалось отправить сообщение. Попробуйте позже или напишите нам на info@alloya.ru.';
export const website_contacts_form_message_label = (): string => 'Сообщение';
export const website_contacts_form_message_placeholder = (): string => 'Расскажите, чем мы можем помочь...';
export const website_contacts_form_name_label = (): string => 'Имя';
export const website_contacts_form_name_placeholder = (): string => 'Иван Иванов';
export const website_contacts_form_submit = (): string => 'Отправить';
export const website_contacts_form_success = (): string => 'Спасибо! Мы свяжемся с вами в ближайшее время.';
export const website_contacts_form_title = (): string => 'Напишите нам';
export const website_contacts_info_title = (): string => 'Контактная информация';
export const website_contacts_legal_title = (): string => 'Реквизиты';
export const website_contacts_meta_description = (): string =>
	'Свяжитесь с командой Аллоя. Электронная почта, адрес и форма обратной связи.';
export const website_contacts_meta_title = (): string => 'Контакты · аллоя';
export const website_contacts_phone = (): string => '+7 (495) 000-00-00';
export const website_contacts_subtitle = (): string => 'Вопросы, предложения, сотрудничество — мы на связи.';
export const website_contacts_title = (): string => 'Контакты';
export const website_cta_primary = (): string => 'Узнать цены';
export const website_cta_subtitle = (): string => 'Через пять минут — он уже на телефоне.';
export const website_cta_title = (): string => 'Наймите первого ИИ-сотрудника.';
export const website_differentiators_listening_description = (): string =>
	'Один клик — и вы в эфире любого звонка. Не запись, не транскрипция. Реальный разговор в реальном времени.';
export const website_differentiators_listening_stat = (): string => 'Живой';
export const website_differentiators_listening_statlabel = (): string => 'звук';
export const website_differentiators_listening_title = (): string => 'Слушайте то, что слышит ИИ.';
export const website_differentiators_monitoring_description = (): string =>
	'Звонки в прямом эфире. Транскрипции на лету. Подсказки ассистенту прямо в разговоре — как наставник новичку.';
export const website_differentiators_monitoring_stat = (): string => 'Подсказки';
export const website_differentiators_monitoring_statlabel = (): string => 'шёпотом';
export const website_differentiators_monitoring_title = (): string => 'Вмешивайтесь, когда это важно.';
export const website_differentiators_selfimprove_description = (): string =>
	'ИИ-ассистент сам разбирает ошибки. Сам исправляется. Без заявок, инженеров и долгих консультаций.';
export const website_differentiators_selfimprove_stat = (): string => 'Автономное';
export const website_differentiators_selfimprove_statlabel = (): string => 'обучение';
export const website_differentiators_selfimprove_title = (): string => 'Учится на своих ошибках.';
export const website_differentiators_sentiment_description = (): string =>
	'График настроения, эмоциональные выводы — после каждого звонка. Без опросов. Без догадок.';
export const website_differentiators_sentiment_stat = (): string => 'Настроение';
export const website_differentiators_sentiment_statlabel = (): string => 'звонка';
export const website_differentiators_sentiment_title = (): string => 'Пульс каждого разговора.';
export const website_differentiators_subtitle = (): string => 'Потому что каждый звонок — это чей-то опыт.';
export const website_differentiators_title = (): string => 'Что умеет только аллоя.';
export const website_footer_companycolumn = (): string => 'Компания';
export const website_footer_copyright = (): string => 'ООО «Аллоя»';
export const website_footer_madein = (): string => 'Сделано с душой.';
export const website_footer_privacy = (): string => 'Приватность';
export const website_footer_productcolumn = (): string => 'Продукт';
export const website_footer_tagline = (): string => 'ИИ, который берёт трубку — чтобы вам не пришлось.';
export const website_foundertelegram = (p: { name: string | number }): string => `${p.name} в Telegram`;
export const website_hero_badge = (): string => 'ИИ, который слышит';
export const website_hero_secondarycta = (): string => 'ИИ-сотрудники, которые берут трубку';
export const website_hero_subtitle = (): string => '*и не уходит на обед';
export const website_hero_titlehighlight = (): string => 'слушаю.»';
export const website_hero_titleline1 = (): string => '«Алло, я ';
export const website_legal_company_address = (): string => 'ул. Примерная, д. 1, Москва, 123456, Россия';
export const website_legal_company_director = (): string => 'Покаташкин Евгений Александрович';
export const website_legal_company_director_label = (): string => 'Генеральный директор';
export const website_legal_company_inn = (): string => 'уточняется';
export const website_legal_company_inn_label = (): string => 'ИНН';
export const website_legal_company_kpp = (): string => 'уточняется';
export const website_legal_company_kpp_label = (): string => 'КПП';
export const website_legal_company_name = (): string => 'ООО «Аллоя»';
export const website_legal_company_ogrn = (): string => 'уточняется';
export const website_legal_company_ogrn_label = (): string => 'ОГРН';
export const website_legal_privacy_aitransparency_content = (): string =>
	'Наши голосовые ассистенты — это ИИ-системы, которые взаимодействуют с абонентами по телефону. Каждый абонент информируется в начале разговора о том, что он общается с ИИ-ассистентом. Это уведомление делается самой ИИ-системой в её приветственном сообщении. Мы не используем ИИ-контент, предназначенный для обмана или выдачи себя за реальных людей.';
export const website_legal_privacy_aitransparency_title = (): string => 'Прозрачность ИИ';
export const website_legal_privacy_changes_content = (): string =>
	'Мы оставляем за собой право обновлять настоящую политику конфиденциальности для отражения изменений в практиках обработки данных или требованиях законодательства. Актуальная версия всегда доступна на нашем сайте. Рекомендуем периодически просматривать эту страницу.';
export const website_legal_privacy_changes_title = (): string => 'Изменения настоящей политики';
export const website_legal_privacy_contactforms_content = (): string =>
	'При использовании контактной формы предоставленные вами данные (имя, электронная почта, сообщение) обрабатываются исключительно для ответа на ваш запрос. Обработка осуществляется на основании вашего согласия (ст. 6 152-ФЗ). Данные удаляются после завершения обработки запроса, если иное не предусмотрено законом.';
export const website_legal_privacy_contactforms_title = (): string => 'Контактные формы';
export const website_legal_privacy_cookies_content = (): string =>
	'Мы используем только строго необходимые файлы cookie (язык, токен авторизации, тема оформления). Сторонние аналитические или рекламные cookie не используются. Эти файлы cookie необходимы для функционирования сайта.';
export const website_legal_privacy_cookies_title = (): string => 'Файлы cookie';
export const website_legal_privacy_datasecurity_content = (): string =>
	'Мы применяем надлежащие технические и организационные меры безопасности для защиты ваших персональных данных от несанкционированного доступа, утраты, изменения или раскрытия. К ним относятся: TLS-шифрование при передаче, шифрование хранимых данных, регулярные аудиты безопасности и контроль доступа.';
export const website_legal_privacy_datasecurity_title = (): string => 'Безопасность данных';
export const website_legal_privacy_datasharing_content = (): string =>
	'Мы передаём персональные данные сторонним поставщикам услуг только при необходимости для оказания наших услуг (телефония, доставка электронной почты, обработка ИИ). Все сторонние обработчики связаны поручениями на обработку данных в соответствии со статьёй 6 152-ФЗ. Трансграничная передача данных осуществляется в соответствии со статьёй 12 152-ФЗ.';
export const website_legal_privacy_datasharing_title = (): string => 'Передача данных третьим лицам';
export const website_legal_privacy_democalls_content = (): string =>
	'При инициации демо-звонка мы обрабатываем ваш номер телефона и запись звонка в демонстрационных целях. Звонок обрабатывается голосовым ИИ-ассистентом. Инициируя демо, вы даёте согласие на обработку этих данных. Записи автоматически удаляются через 24 часа.';
export const website_legal_privacy_democalls_title = (): string => 'Демо-звонки';
export const website_legal_privacy_hosting_content = (): string =>
	'Данный сайт и все персональные данные размещены на серверах на территории Российской Федерации в соответствии со статьёй 18 152-ФЗ, которая требует хранения и обработки персональных данных граждан РФ на территории России.';
export const website_legal_privacy_hosting_title = (): string => 'Хостинг данных';
export const website_legal_privacy_intro = (): string =>
	'Мы серьёзно относимся к защите ваших персональных данных. Настоящая политика конфиденциальности информирует вас о том, как мы собираем, обрабатываем и используем ваши персональные данные при посещении нашего сайта и использовании наших услуг, в соответствии с Федеральным законом №152-ФЗ «О персональных данных» и иными применимыми нормативными актами Российской Федерации.';
export const website_legal_privacy_lastupdated = (): string => 'Последнее обновление: апрель 2026';
export const website_legal_privacy_meta_description = (): string =>
	'Политика конфиденциальности и информация об обработке персональных данных ООО «Аллоя» в соответствии с 152-ФЗ.';
export const website_legal_privacy_meta_title = (): string => 'Политика конфиденциальности · аллоя';
export const website_legal_privacy_operator_content = (): string =>
	'Оператором персональных данных на данном сайте является: ООО «Аллоя», ул. Примерная, д. 1, Москва, 123456, Россия. Email: privacy@alloya.ru. Оператор определяет цели и средства обработки персональных данных в соответствии с 152-ФЗ.';
export const website_legal_privacy_operator_title = (): string => 'Оператор персональных данных';
export const website_legal_privacy_personaldata_content = (): string =>
	'Персональные данные — любая информация, относящаяся к прямо или косвенно определённому или определяемому физическому лицу (субъекту персональных данных) в соответствии со статьёй 3 152-ФЗ. Это включает такие данные, как имя, адрес электронной почты, номер телефона или другие данные, собираемые при использовании нашего сайта.';
export const website_legal_privacy_personaldata_title = (): string => 'Персональные данные';
export const website_legal_privacy_retention_content = (): string =>
	'Персональные данные хранятся только до тех пор, пока это необходимо для достижения целей, ради которых они были собраны, или в соответствии с требованиями законодательства. Записи звонков хранятся до 365 дней. Данные учётной записи хранятся до её удаления. Вы можете запросить удаление ваших данных в любое время.';
export const website_legal_privacy_retention_title = (): string => 'Сроки хранения данных';
export const website_legal_privacy_rights_content = (): string =>
	'В соответствии с 152-ФЗ вы имеете право: получить доступ к своим персональным данным (ст. 14), потребовать исправления неточных данных (ст. 14), потребовать удаления данных (ст. 21), отозвать согласие на обработку (ст. 9) и получить информацию о том, как обрабатываются ваши данные. Для реализации своих прав обратитесь по адресу privacy@alloya.ru.';
export const website_legal_privacy_rights_title = (): string => 'Ваши права';
export const website_legal_privacy_serverlogs_content = (): string =>
	'При посещении нашего сайта серверы автоматически собирают определённую техническую информацию, включая IP-адрес, тип браузера, время доступа и запрашиваемую страницу. Эти данные обрабатываются для обеспечения безопасности и стабильности работы наших сервисов в соответствии со статьёй 6 152-ФЗ.';
export const website_legal_privacy_serverlogs_title = (): string => 'Автоматический сбор данных (серверные журналы)';
export const website_legal_privacy_title = (): string => 'Политика конфиденциальности';
export const website_lifecycle_configure_description = (): string =>
	'Выберите роль, настройте характер, поделитесь знаниями.';
export const website_lifecycle_configure_title = (): string => 'Нанимайте';
export const website_lifecycle_deploy_description = (): string => 'Назначьте номер, включите — реальные звонки пошли.';
export const website_lifecycle_deploy_title = (): string => 'Запускайте';
export const website_lifecycle_monitor_description = (): string =>
	'Звонки в реальном времени, транскрипции на лету, подсказки прямо в разговоре.';
export const website_lifecycle_monitor_title = (): string => 'Наблюдайте';
export const website_lifecycle_optimize_description = (): string =>
	'ИИ учится на каждом звонке и повышает качество своих ответов.';
export const website_lifecycle_optimize_title = (): string => 'Улучшайте';
export const website_lifecycle_subtitle = (): string => 'От найма до первого звонка — за одно утро.';
export const website_lifecycle_title = (): string => 'Запуск до обеда.';
export const website_meta_homedescription = (): string =>
	'Голосовые ИИ-ассистенты — ответ за секунду, исходящие кампании пока вы спите. 152-ФЗ, хостинг в России. Запуск за 5 минут.';
export const website_meta_hometitle = (): string => 'аллоя · ИИ-сотрудники, которые берут трубку.';
export const website_meta_titlesuffix = (): string => 'аллоя';
export const website_nav_about = (): string => 'О нас';
export const website_nav_api = (): string => 'API';
export const website_nav_assistants = (): string => 'Ассистенты';
export const website_nav_dashboard = (): string => 'Кабинет';
export const website_nav_home = (): string => 'Главная';
export const website_nav_login = (): string => 'Войти';
export const website_nav_platform = (): string => 'Платформа';
export const website_nav_pricing = (): string => 'Цены';
export const website_nav_solutions = (): string => 'Решения';
export const website_platform_analytics_description = (): string =>
	'Каждый звонок — как на ладони: настроение, успех, результаты, тенденции. Выявляйте проблемы до того, как они станут закономерностью. Принимайте решения на основе данных, а не интуиции.';
export const website_platform_analytics_feature1 = (): string => 'Анализ настроения на протяжении звонка';
export const website_platform_analytics_feature2 = (): string => 'Десятки отслеживаемых результатов звонков';
export const website_platform_analytics_feature3 = (): string => 'Панели производительности и тенденции';
export const website_platform_analytics_imagealt = (): string =>
	'Детальный просмотр звонка с полной транскрипцией и анализом настроения';
export const website_platform_analytics_label = (): string => 'Аналитика';
export const website_platform_analytics_title = (): string => 'Понимайте каждый разговор.';
export const website_platform_campaigns_description = (): string =>
	'Загрузите список контактов и запустите. Напоминания о записи, контроль оплаты, опросы клиентов — ИИ аллоя справится со всем.';
export const website_platform_campaigns_feature1 = (): string => 'Массовая загрузка списков контактов';
export const website_platform_campaigns_feature2 = (): string => 'Запланированные и немедленные кампании';
export const website_platform_campaigns_feature3 = (): string => 'Отслеживание результатов по каждому звонку';
export const website_platform_campaigns_imagealt = (): string =>
	'Интерфейс управления кампаниями со списками контактов и расписанием';
export const website_platform_campaigns_label = (): string => 'Кампании';
export const website_platform_campaigns_title = (): string => 'Сотни звонков, пока вы спите.';
export const website_platform_dashboard_description = (): string =>
	'Звонки, успех, длительность, расходы — всё на одном экране. Разбивка по неделям, настроение, история звонков. Один экран — полный контроль.';
export const website_platform_dashboard_feature1 = (): string =>
	'KPI на одном экране — звонки, процент успеха, расходы';
export const website_platform_dashboard_feature2 = (): string => 'Графики объёма звонков и настроений';
export const website_platform_dashboard_feature3 = (): string => 'Лента последних звонков с результатами и стоимостью';
export const website_platform_dashboard_imagealt = (): string =>
	'Обзор панели управления с KPI звонков и графиками активности';
export const website_platform_dashboard_label = (): string => 'Панель';
export const website_platform_dashboard_title = (): string => 'Ваш центр управления.';
export const website_platform_hero_subtitle = (): string =>
	'Нанимайте ИИ. Обучайте под свой бизнес. Направляйте вживую. Каждый звонок — лучше предыдущего.';
export const website_platform_hero_title = (): string => 'Одна платформа. Полноценная телефонная команда.';
export const website_platform_integrations_description = (): string =>
	'Ваш ИИ общается с вашей CRM, обновляет календарь и подтягивает данные клиентов прямо во время звонка. Готовые интеграции, действия в реальном времени и полный REST API — подключайте что угодно.';
export const website_platform_integrations_feature1 = (): string => 'Получайте уведомление в момент окончания звонка';
export const website_platform_integrations_feature2 = (): string => 'Подтягивайте данные клиентов во время звонка';
export const website_platform_integrations_feature3 = (): string => 'Подключайте свою систему через API';
export const website_platform_integrations_imagealt = (): string =>
	'Интерактивная документация API со справочником адресов API';
export const website_platform_integrations_label = (): string => 'Интеграции';
export const website_platform_integrations_title = (): string => 'Легко работает с вашими инструментами.';
export const website_platform_knowledge_description = (): string =>
	'Загрузите FAQ, документацию и прайсы — ИИ читает всё и отвечает по ним прямо во время звонка. Точные ответы клиентам. Меньше повторных обращений вам.';
export const website_platform_knowledge_feature1 = (): string => 'Загрузка документов и сайтов';
export const website_platform_knowledge_feature2 = (): string => 'Автоматическое разбиение и индексация';
export const website_platform_knowledge_feature3 = (): string =>
	'Извлечение знаний в реальном времени во время звонков';
export const website_platform_knowledge_imagealt = (): string => 'Интерфейс загрузки и управления базой знаний';
export const website_platform_knowledge_label = (): string => 'База знаний';
export const website_platform_knowledge_title = (): string => 'Ваши знания, их экспертиза.';
export const website_platform_meta_description = (): string =>
	'Нанимайте, обучайте и направляйте ИИ-голосовых ассистентов для среднего бизнеса. Анализ настроения, мониторинг в реальном времени, кампании и интеграции. Сделано в России.';
export const website_platform_meta_title = (): string => 'Платформа · аллоя';
export const website_platform_monitoring_description = (): string =>
	'Активные звонки с транскрипцией в реальном времени. Обе стороны — прямо перед глазами. Шепните подсказку ИИ посреди разговора — как наставник новичку, но который никогда не нервничает.';
export const website_platform_monitoring_feature1 = (): string => 'Транскрипция звонков в реальном времени';
export const website_platform_monitoring_feature2 = (): string => 'Подсказки ассистенту во время звонка';
export const website_platform_monitoring_feature3 = (): string => 'Перехват звонка в реальном времени';
export const website_platform_monitoring_imagealt = (): string =>
	'Мониторинг звонков в реальном времени с транскрипцией';
export const website_platform_monitoring_label = (): string => 'Мониторинг';
export const website_platform_monitoring_title = (): string => 'Направляйте свой ИИ в реальном времени.';
export const website_platform_security_description = (): string =>
	'Каждая запись, каждая транскрипция, каждый байт — зашифрован и хранится на серверах в России. Никакой настройки безопасности с вашей стороны.';
export const website_platform_security_feature1 = (): string => 'Всё зашифровано при хранении (AES-256)';
export const website_platform_security_feature2 = (): string => 'Каждое соединение зашифровано при передаче (TLS)';
export const website_platform_security_feature3 = (): string => '100% хостинг в России, полное соответствие 152-ФЗ';
export const website_platform_security_imagealt = (): string =>
	'Управление API-ключами с безопасной генерацией токенов';
export const website_platform_security_label = (): string => 'Безопасность';
export const website_platform_security_title = (): string => 'Банковский уровень безопасности.';
export const website_platform_voiceagents_description = (): string =>
	'Выбирайте из готовых ролей — продажи, поддержка, запись на приём, квалификация клиентов, реактивация клиентов и другие — или создавайте собственные с нуля. Каждая роль включает встроенные лучшие практики. Настройте голос, характер и правила под свой бренд.';
export const website_platform_voiceagents_feature1 = (): string => 'Естественные, человечные разговоры';
export const website_platform_voiceagents_feature2 = (): string => 'Мультиязычная поддержка из коробки';
export const website_platform_voiceagents_feature3 = (): string => 'Настройка голоса и характера';
export const website_platform_voiceagents_imagealt = (): string =>
	'Сетка выбора ролей со специализированными типами ИИ-ассистентов';
export const website_platform_voiceagents_label = (): string => 'Голосовые ассистенты';
export const website_platform_voiceagents_title = (): string => 'Специалист для каждой задачи.';
export const website_pricing_alt_cta_platform = (): string => 'Смотреть платформу';
export const website_pricing_alt_cta_register = (): string => 'Начать бесплатно';
export const website_pricing_alt_subtitle = (): string =>
	'50 минут бесплатно. Настройка за 5 минут. Контракт — не нужен.';
export const website_pricing_alt_title = (): string => 'Хватит переплачивать.';
export const website_pricing_calc_ai_cost = (): string => 'С аллоя';
export const website_pricing_calc_avg_duration = (): string => 'Типичный звонок';
export const website_pricing_calc_calls_per_day = (): string => 'Звонков в день';
export const website_pricing_calc_employee_cost = (): string => 'Сотрудники';
export const website_pricing_calc_min_short = (): string => 'мин';
export const website_pricing_calc_monthly_volume = (): string => 'мин / мес';
export const website_pricing_calc_per_month = (): string => '/ мес';
export const website_pricing_calc_savings = (): string => 'Ваша экономия';
export const website_pricing_examples_footer = (): string =>
	'Расчёт: 22 рабочих дня, 500 ₽/час стоимость сотрудника, до 6 часов звонков на человека в день.';
export const website_pricing_examples_subtitle = (): string => 'Двигайте ползунки — увидите разницу.';
export const website_pricing_examples_title = (): string => 'Считайте экономию.';
export const website_pricing_faq_aidetection_a = (): string =>
	'Послушайте наши демо — большинство звонящих не замечают разницы. При необходимости ИИ может представиться как ассистент или перевести на человека в любой момент.';
export const website_pricing_faq_aidetection_q = (): string => 'Клиенты поймут, что разговаривают с ИИ?';
export const website_pricing_faq_calls_a = (): string =>
	'От 8 ₽ до 12 ₽/мин сверх включённых, в зависимости от тарифа. Потребление видно в панели управления в любое время.';
export const website_pricing_faq_calls_q = (): string => 'Сколько стоит звонок?';
export const website_pricing_faq_cancel_a = (): string =>
	'Да, в любой момент. Без штрафов, без скрытых условий. Неиспользованные минуты сохраняются до конца периода.';
export const website_pricing_faq_cancel_q = (): string => 'Можно ли отменить подписку?';
export const website_pricing_faq_integrations_a = (): string =>
	'Да — готовые интеграции с популярными CRM, действия в реальном времени для задач во время разговора и полный REST API. Подключайте свою CRM, календарь, систему запросов или что угодно ещё.';
export const website_pricing_faq_integrations_q = (): string => 'Можно ли интегрировать с моими инструментами?';
export const website_pricing_faq_legalentity_a = (): string =>
	'Да. Для безналичного расчёта поддерживаются ООО, ИП, АО и НКО. Вы указываете реквизиты в личном кабинете и запрашиваете счёт — мы выставляем его в T-Bank Бизнес на ваш ИНН. После оплаты подписка активируется автоматически; акт и счёт-фактура приходят на электронную почту бухгалтерии.';
export const website_pricing_faq_legalentity_q = (): string =>
	'У меня ООО или ИП — можно получить счёт и закрывающие документы?';
export const website_pricing_faq_metering_a = (): string =>
	'Каждый тариф включает фиксированное число минут в месяц. Списание посекундное, чтобы вы не переплачивали за неполные минуты. Неиспользованные минуты не переносятся на следующий месяц. Превышение оплачивается по сниженному тарифу — ставка указана на странице «Цены» и видна в панели управления в любой момент.';
export const website_pricing_faq_metering_q = (): string => 'Как учитываются минуты и что происходит при превышении?';
export const website_pricing_faq_mistakes_a = (): string =>
	'Вы слушаете звонки в реальном времени и подсказываете ИИ прямо во время разговора — как наставник новому сотруднику. К тому же ваш ассистент учится после каждого звонка и не повторяет ошибок.';
export const website_pricing_faq_mistakes_q = (): string => 'Что если ИИ ответит неправильно?';
export const website_pricing_faq_numbers_a = (): string =>
	'Нет — тариф покрывает работу ИИ и минуты разговора. Сам номер арендуется у оператора связи: стоимость зависит от типа (городской, федеральный 8-800, международный) и региона. Подключайте сколько угодно номеров — мы не ограничиваем их количество и не берём наценку за аренду.';
export const website_pricing_faq_numbers_q = (): string => 'Входит ли аренда телефонного номера в тариф?';
export const website_pricing_faq_paymentmethods_a = (): string =>
	'Доступны два способа. 1) Онлайн через CloudPayments — картой, по СБП, T‑Pay, SberPay или MIR Pay. Подходит для малого бизнеса, автосписания и чек 54-ФЗ приходят на email. 2) По безналу через T-Bank Бизнес — для ООО, ИП и АО. Заполняете реквизиты в настройках, запрашиваете счёт, оплачиваете с расчётного счёта — подписка активируется автоматически после поступления средств.';
export const website_pricing_faq_numbersuspension_a = (): string =>
	'Если на балансе не хватит на месячную плату за номер, он переходит в статус «приостановлен» — звонки на него не принимаются, но номер закреплён за вашим аккаунтом 30 дней. После пополнения баланса он автоматически возвращается в работу — без обращения в поддержку. По истечении 30 дней без оплаты номер освобождается обратно к оператору. Своих SIP-номеров это не касается — там вы платите оператору напрямую.';
export const website_pricing_faq_numbersuspension_q = (): string =>
	'Что будет с номером, если на балансе закончатся деньги?';
export const website_pricing_faq_operatorlicense_a = (): string =>
	'Нет — мы работаем как SaaS на лицензированном операторе связи Voximplant (ООО «Фастком»). Облачные номера юридически арендуются у Voximplant и остаются на их учёте; вы — пользователь сервиса, а не субъект связи по 126-ФЗ. SORM, регистрация в Роскомнадзоре и обязательства оператора — всё это лежит на стороне Voximplant. Если вы подключаете свой SIP-транк, он вообще не задействует наш правовой контур — номер остаётся у вашего оператора.';
export const website_pricing_faq_operatorlicense_q = (): string =>
	'Нужна ли мне лицензия оператора связи или регистрация в Роскомнадзоре?';
export const website_pricing_faq_paymentmethods_q = (): string => 'Как можно оплатить подписку?';
export const website_pricing_faq_privacy_a = (): string =>
	'Полностью. Все персональные данные хранятся на серверах в России в соответствии с 152-ФЗ. Мы обеспечиваем шифрование при передаче и хранении, соглашения на обработку данных и полный экспорт данных — всё, что вы ожидаете.';
export const website_pricing_faq_privacy_q = (): string => 'Соответствует ли платформа 152-ФЗ?';
export const website_pricing_faq_scripts_a = (): string =>
	'Нет. Мы ненавидим жесткие сценарии — они звучат неестественно. Вы просто даете ИИ ссылку на ваш сайт, прайс-лист или документ с описанием услуг. Он сам изучит базу знаний за пару минут и начнет общаться свободно, как хорошо обученный стажер.';
export const website_pricing_faq_scripts_q = (): string => 'Нужно ли мне писать для него сценарии?';
export const website_pricing_faq_setup_a = (): string =>
	'Большинство команд запускаются менее чем за 5 минут. Выберите роль, поделитесь знаниями, назначьте номер телефона — готово. Без программирования, без IT-отдела.';
export const website_pricing_faq_setup_q = (): string => 'Сколько времени занимает настройка?';
export const website_pricing_faq_subtitle = (): string => 'Что у нас обычно спрашивают.';
export const website_pricing_faq_title = (): string => 'Вопросы? Отвечаем.';
export const website_pricing_faq_transfer_a = (): string =>
	'ИИ мгновенно переведет звонок на вашего живого сотрудника или, если все заняты, вежливо попрощается и пришлёт вам на почту расшифровку разговора. Вы не потеряете ни одного горячего клиента.';
export const website_pricing_faq_transfer_q = (): string => 'А если клиент попросит позвать менеджера?';
export const website_pricing_faq_trial_a = (): string =>
	'После регистрации вы сразу получаете 50 бесплатных минут разговора — без карты и без ограничения по времени. Создавайте ассистентов, подключайте номера, тестируйте сценарии. Когда минуты закончатся, выберите тариф и продолжайте работать — все настройки сохраняются.';
export const website_pricing_faq_trial_q = (): string => 'Как работает бесплатный пробный период?';
export const website_pricing_hero_subtitle = (): string => '*и не просит прибавку';
export const website_pricing_hero_title = (): string => 'Дешевле секретаря.';
export const website_pricing_howitworks_step1_description = (): string =>
	'Три тарифа с включёнными минутами. Чем больше объём — тем ниже цена.';
export const website_pricing_howitworks_step1_title = (): string => 'Выберите тариф';
export const website_pricing_howitworks_step2_description = (): string =>
	'Назначьте номер телефона. Ваш ИИ доступен сразу — 24/7.';
export const website_pricing_howitworks_step2_title = (): string => 'Назначьте номер';
export const website_pricing_howitworks_step3_description = (): string =>
	'Продажи, поддержка, запись на приём, любую другую или даже свою.';
export const website_pricing_howitworks_step3_title = (): string => 'Укажите роль';
export const website_pricing_howitworks_title = (): string => 'Просто как раз-два-три.';
export const website_pricing_included_analytics_description = (): string =>
	'Мониторинг в реальном времени, транскрипции, анализ настроения, резюме — всё на одном экране.';
export const website_pricing_included_analytics_stat = (): string => '24/7';
export const website_pricing_included_analytics_statlabel = (): string => 'мониторинг';
export const website_pricing_included_analytics_title = (): string => 'Аналитика';
export const website_pricing_included_api_description = (): string =>
	'Подключайте CRM, календарь или тикет-систему. Действия во время разговора включены.';
export const website_pricing_included_api_stat = (): string => 'API';
export const website_pricing_included_api_statlabel = (): string => 'доступ';
export const website_pricing_included_api_title = (): string => 'Интеграция через REST API';
export const website_pricing_included_assistants_description = (): string =>
	'Создавайте столько ассистентов, сколько нужно — для каждого отдела, локации и задачи.';
export const website_pricing_included_assistants_stat = (): string => '∞';
export const website_pricing_included_assistants_statlabel = (): string => 'ассистентов';
export const website_pricing_included_assistants_title = (): string => 'Безлимит ассистентов';
export const website_pricing_included_knowledge_description = (): string =>
	'Загружайте документы или целые сайты. ИИ аллоя отвечает на основе вашей информации.';
export const website_pricing_included_knowledge_stat = (): string => 'RAG';
export const website_pricing_included_knowledge_statlabel = (): string => 'контекст';
export const website_pricing_included_knowledge_title = (): string => 'База знаний';
export const website_pricing_included_numbers_description = (): string =>
	'Подключайте городские, федеральные 8-800 и международные номера — сколько нужно.';
export const website_pricing_included_numbers_stat = (): string => '∞';
export const website_pricing_included_numbers_statlabel = (): string => 'номеров';
export const website_pricing_included_numbers_title = (): string => 'Безлимит номеров';
export const website_pricing_included_security_description = (): string =>
	'Серверы в России, шифрование, соглашения об обработке данных — всё включено.';
export const website_pricing_included_security_stat = (): string => 'RU';
export const website_pricing_included_security_statlabel = (): string => 'хостинг';
export const website_pricing_included_security_title = (): string => '152-ФЗ и безопасность';
export const website_pricing_included_subtitle = (): string =>
	'Без скрытых доплат. Все возможности доступны в каждом тарифе.';
export const website_pricing_included_title = (): string => 'Все функции. Всегда.';
export const website_pricing_meta_description = (): string =>
	'Голосовые ИИ-ассистенты — три тарифа с включёнными минутами. Неограниченное число ассистентов. Соответствует 152-ФЗ, хостинг в России.';
export const website_pricing_meta_title = (): string => 'Цены · аллоя';
export const website_pricing_rails_card_description = (): string =>
	'Через CloudPayments для физлиц, самозанятых и ИП. Подписка привязывается к карте и продлевается автоматически раз в месяц.';
export const website_pricing_rails_card_feature_methods = (): string => 'Visa, Mastercard, МИР, СБП, SberPay, T-Pay';
export const website_pricing_rails_card_feature_receipt = (): string => 'Электронный чек 54-ФЗ';
export const website_pricing_rails_card_feature_refund = (): string => 'Возврат в течение 14 дней';
export const website_pricing_rails_card_title = (): string => 'Онлайн-оплата';
export const website_pricing_rails_subtitle = (): string =>
	'Выберите подходящий для вашей бухгалтерии способ — тариф и включённые минуты одинаковы.';
export const website_pricing_rails_title = (): string => 'Два способа оплаты.';
export const website_pricing_rails_wire_description = (): string =>
	'Счёт в T-Bank Бизнес для ООО, ИП и АО. Подписка активируется автоматически после поступления средств на расчётный счёт.';
export const website_pricing_rails_wire_feature_accounting = (): string => 'Акт и счёт-фактура для бухгалтерии';
export const website_pricing_rails_wire_feature_forms = (): string => 'Для ООО, ИП, АО и НКО';
export const website_pricing_rails_wire_feature_manual = (): string => 'Активация по факту поступления';
export const website_pricing_rails_wire_title = (): string => 'Безналичный расчёт';
export const website_pricing_tier_annual_note = (): string => 'При оплате за год — 2 месяца бесплатно.';
export const website_pricing_tier_cta = (): string => 'Начать бесплатно';
export const website_pricing_tier_feature_all = (): string => 'Все функции включены';
export const website_pricing_tier_included = (): string => 'минут включено';
export const website_pricing_tier_oasis_desc = (): string => 'Для крупного бизнеса.';
export const website_pricing_tier_oasis_name = (): string => 'Оазис';
export const website_pricing_tier_overage = (): string => 'за дополнительную минуту';
export const website_pricing_tier_per_month = (): string => '/ мес';
export const website_pricing_tier_sprout_desc = (): string => 'Для малого бизнеса.';
export const website_pricing_tier_sprout_name = (): string => 'Росток';
export const website_pricing_tier_tree_desc = (): string => 'Для растущих компаний.';
export const website_pricing_tier_tree_name = (): string => 'Дерево';
export const website_pricing_toggle_annual = (): string => 'Ежегодно';
export const website_pricing_toggle_monthly = (): string => 'Ежемесячно';
export const website_sections_aboutthisrole = (): string => 'Об этой роли';
export const website_sections_getstarted = (): string => 'Начать';
export const website_sections_hero = (): string => 'Главный блок';
export const website_sections_keydifferentiators = (): string => 'Ключевые преимущества';
export const website_sections_relatedroles = (): string => 'Похожие роли';
export const website_sections_rolehero = (): string => 'Герой роли';
export const website_sections_trustsignals = (): string => 'Сигналы доверия';
export const website_sections_trythisrole = (): string => 'Попробовать эту роль';
export const website_sections_verticalcrosssell = (): string => 'Другие отрасли';
export const website_sections_verticalhero = (): string => 'Отраслевое решение';
export const website_sections_verticalroles = (): string => 'Подходящие ассистенты';
export const website_sections_verticalstats = (): string => 'Статистика отрасли';
export const website_sections_verticaltrust = (): string => 'Безопасность и соответствие';
export const website_sections_verticalusecases = (): string => 'Сценарии использования';
export const website_testcall_callended = (): string => 'Звонок завершён';
export const website_testcall_consent = (): string => 'Один звонок — услышьте сами.';
export const website_testcall_dialog_title = (): string => 'Демо-звонок';
export const website_testcall_didntring = (): string => 'Не позвонили? Попробуйте ещё раз';
export const website_testcall_errortitle = (): string => 'Не удалось подключиться';
export const website_testcall_livelabel = (): string => 'Живой';
export const website_testcall_phoneplaceholder = (): string => '+7 999 123 4567';
export const website_testcall_submit = (): string => 'Позвонить';
export const website_testcall_success = (): string => 'Ваш телефон звонит!';
export const website_testcall_successsubtext = (): string => 'Возьмите трубку — ваш будущий ИИ-сотрудник на проводе';
export const website_testcall_tryagain = (): string => 'Попробовать снова';
export const website_trust_152fz = (): string => 'Соответствует 152-ФЗ';
export const website_trust_freetrial = (): string => '50 бесплатных минут';
export const website_trust_latency = (): string => 'Ответ менее чем за секунду';
export const website_trust_ruhosted = (): string => 'Хостинг в России';
export const website_verticals_avtosalony_cta_subtitle = (): string =>
	'Послушайте, как естественно ИИ-ассистент общается с вашими клиентами. Без контракта, без платы за подключение.';
export const website_verticals_avtosalony_cta_title = (): string => 'Услышьте разницу — за 30 секунд.';
export const website_verticals_avtosalony_hero_badge = (): string => 'Для автосалонов';
export const website_verticals_avtosalony_hero_subtitle = (): string =>
	'В 2025 году продано 1,33 млн новых и 6,24 млн подержанных автомобилей — но ~16% входящих звонков в дилерские центры остаются без ответа. Каждый пропущенный звонок — это потерянный клиент с высоким чеком.';
export const website_verticals_avtosalony_hero_title = (): string =>
	'Пропущенный звонок — потерянная продажа автомобиля.';
export const website_verticals_avtosalony_meta_description = (): string =>
	'ИИ-телефонный ассистент для автосалонов — квалификация клиентов, запись на тест-драйв, проверка наличия и сервисные напоминания. Интеграция с AmoCRM и Битрикс24. Соответствует 152-ФЗ.';
export const website_verticals_avtosalony_meta_title = (): string => 'ИИ-телефонный ассистент для автосалонов · аллоя';
export const website_verticals_avtosalony_nav_label = (): string => 'Автосалоны';
export const website_verticals_avtosalony_nav_tagline = (): string => 'Ни один клиент не останется без ответа.';
export const website_verticals_avtosalony_roles_title = (): string => 'Ассистенты, созданные для вашего автосалона.';
export const website_verticals_avtosalony_stats_s1 = (): string => '1,33 млн';
export const website_verticals_avtosalony_stats_s1label = (): string =>
	'новых автомобилей продано в России в 2025 году';
export const website_verticals_avtosalony_stats_s2 = (): string => '~16%';
export const website_verticals_avtosalony_stats_s2label = (): string =>
	'входящих звонков в автосалоны остаются без ответа по данным коллтрекинга';
export const website_verticals_avtosalony_stats_s3 = (): string => '6,24 млн';
export const website_verticals_avtosalony_stats_s3label = (): string =>
	'автомобилей с пробегом перепродано в 2025 году — исторический рекорд рынка';
export const website_verticals_avtosalony_stats_source = (): string =>
	'Источники: Автостат 2025 (autostat.ru), Ringostat — аналитика автобизнеса 2024, Автостат — рынок автомобилей с пробегом 2025';
export const website_verticals_avtosalony_usecases_title = (): string => 'Что аллоя берёт на себя в вашем автосалоне.';
export const website_verticals_avtosalony_usecases_uc1_description = (): string =>
	'Клиент звонит узнать цену или наличие — ИИ выясняет бюджет, потребность в кредите или трейд-ин и передаёт горячего клиента в отдел продаж.';
export const website_verticals_avtosalony_usecases_uc1_f1 = (): string => 'Выяснение бюджета и предпочтений по модели';
export const website_verticals_avtosalony_usecases_uc1_f2 = (): string =>
	'Уточнение потребности в кредитовании и трейд-ин';
export const website_verticals_avtosalony_usecases_uc1_f3 = (): string =>
	'Передача квалифицированного клиента в AmoCRM или Битрикс24';
export const website_verticals_avtosalony_usecases_uc1_label = (): string => 'Квалификация клиентов';
export const website_verticals_avtosalony_usecases_uc1_title = (): string =>
	'Квалифицируйте покупателей — с первого звонка.';
export const website_verticals_avtosalony_usecases_uc2_description = (): string =>
	'Потенциальный покупатель звонит записаться на тест-драйв — ИИ подбирает удобное время, фиксирует предпочтения и подтверждает запись.';
export const website_verticals_avtosalony_usecases_uc2_f1 = (): string =>
	'Подбор даты и времени с учётом графика салона';
export const website_verticals_avtosalony_usecases_uc2_f2 = (): string =>
	'Фиксация модели, комплектации и контактных данных';
export const website_verticals_avtosalony_usecases_uc2_f3 = (): string =>
	'Автоматическое подтверждение и напоминание перед визитом';
export const website_verticals_avtosalony_usecases_uc2_label = (): string => 'Запись на тест-драйв';
export const website_verticals_avtosalony_usecases_uc2_title = (): string =>
	'Записывайте на тест-драйв — не отвлекая менеджеров.';
export const website_verticals_avtosalony_usecases_uc3_description = (): string =>
	'ИИ напоминает клиентам о плановом ТО, сезонной смене шин или готовности заказ-наряда — и сразу записывает на сервис.';
export const website_verticals_avtosalony_usecases_uc3_f1 = (): string =>
	'Исходящие звонки по расписанию ТО из вашей базы';
export const website_verticals_avtosalony_usecases_uc3_f2 = (): string => 'Напоминание о сезонном шиномонтаже и акциях';
export const website_verticals_avtosalony_usecases_uc3_f3 = (): string => 'Запись на сервис прямо во время звонка';
export const website_verticals_avtosalony_usecases_uc3_label = (): string => 'Сервисные напоминания';
export const website_verticals_avtosalony_usecases_uc3_title = (): string =>
	'Напоминайте о сервисе — вовремя и автоматически.';
export const website_verticals_avtosalony_usecases_uc4_description = (): string =>
	'Клиент спрашивает, есть ли конкретная модель в наличии — ИИ проверяет базу склада и сообщает актуальную информацию по телефону.';
export const website_verticals_avtosalony_usecases_uc4_f1 = (): string =>
	'Проверка наличия по модели, цвету и комплектации';
export const website_verticals_avtosalony_usecases_uc4_f2 = (): string => 'Информирование о сроках поставки и ценах';
export const website_verticals_avtosalony_usecases_uc4_f3 = (): string =>
	'Фиксация заявки на автомобиль, если его нет в наличии';
export const website_verticals_avtosalony_usecases_uc4_label = (): string => 'Наличие на складе';
export const website_verticals_avtosalony_usecases_uc4_title = (): string =>
	'Отвечайте о наличии — без ожидания на линии.';
export const website_verticals_avtoservisy_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и оцените сами.';
export const website_verticals_avtoservisy_cta_title = (): string => 'Послушайте, как звучит ваш новый администратор.';
export const website_verticals_avtoservisy_hero_badge = (): string => 'Для независимых автосервисов и СТО';
export const website_verticals_avtoservisy_hero_subtitle = (): string =>
	'Рынок автосервиса достиг 1,2 трлн рублей, но спрос на механиков вырос на 189% за год. Более 130 тысяч СТО борются за кадры — и теряют клиентов на пропущенных звонках.';
export const website_verticals_avtoservisy_hero_title = (): string => 'У ваших мастеров руки в масле — не на телефоне.';
export const website_verticals_avtoservisy_meta_description = (): string =>
	'ИИ-телефонный ассистент для автосервисов — автоматическая запись на ТО и ремонт, уведомления о готовности автомобиля, напоминания о сервисе. Соответствует 152-ФЗ, сделано в России.';
export const website_verticals_avtoservisy_meta_title = (): string =>
	'ИИ-телефонный ассистент для автосервисов и СТО · аллоя';
export const website_verticals_avtoservisy_nav_label = (): string => 'Автосервисы';
export const website_verticals_avtoservisy_nav_tagline = (): string => 'Ни один звонок клиента без ответа.';
export const website_verticals_avtoservisy_roles_title = (): string => 'Ассистенты, созданные для вашего автосервиса.';
export const website_verticals_avtoservisy_stats_s1 = (): string => '130 200';
export const website_verticals_avtoservisy_stats_s1label = (): string =>
	'автосервисов и СТО работают в России по данным АВТОСТАТ';
export const website_verticals_avtoservisy_stats_s2 = (): string => '1,2 трлн ₽';
export const website_verticals_avtoservisy_stats_s2label = (): string =>
	'объём рынка автосервисных услуг в России в 2024 году';
export const website_verticals_avtoservisy_stats_s3 = (): string => '+189%';
export const website_verticals_avtoservisy_stats_s3label = (): string =>
	'рост спроса на автомехаников за год — острейший кадровый дефицит в отрасли';
export const website_verticals_avtoservisy_stats_source = (): string =>
	'Источники: АВТОСТАТ 2025 — реестр СТО, АВТОСТАТ — рынок автосервиса 2024, Avito Работа / Autonews 2025';
export const website_verticals_avtoservisy_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем автосервисе.';
export const website_verticals_avtoservisy_usecases_uc1_description = (): string =>
	'Клиент звонит по поводу замены масла, диагностики или кузовного ремонта — ИИ-ассистент уточняет марку автомобиля, вид работ и записывает на свободное время.';
export const website_verticals_avtoservisy_usecases_uc1_f1 = (): string =>
	'Проверка свободных слотов и запись на удобное время';
export const website_verticals_avtoservisy_usecases_uc1_f2 = (): string =>
	'Сбор данных об автомобиле: марка, модель, год, пробег';
export const website_verticals_avtoservisy_usecases_uc1_f3 = (): string =>
	'Подтверждение записи по телефону с указанием адреса';
export const website_verticals_avtoservisy_usecases_uc1_label = (): string => 'Запись на ремонт';
export const website_verticals_avtoservisy_usecases_uc1_title = (): string =>
	'Записывайте на ТО и ремонт — круглосуточно.';
export const website_verticals_avtoservisy_usecases_uc2_description = (): string =>
	'Когда ремонт завершён, ИИ автоматически звонит владельцу и сообщает, что автомобиль готов к выдаче. Мастерам больше не нужно отвлекаться на обзвон.';
export const website_verticals_avtoservisy_usecases_uc2_f1 = (): string =>
	'Автоматический исходящий звонок при завершении ремонта';
export const website_verticals_avtoservisy_usecases_uc2_f2 = (): string =>
	'Информирование о стоимости выполненных работ';
export const website_verticals_avtoservisy_usecases_uc2_f3 = (): string =>
	'Согласование удобного времени для получения автомобиля';
export const website_verticals_avtoservisy_usecases_uc2_label = (): string => 'Уведомления о готовности';
export const website_verticals_avtoservisy_usecases_uc2_title = (): string =>
	'Сообщайте о готовности автомобиля — без отвлечения мастеров.';
export const website_verticals_avtoservisy_usecases_uc3_description = (): string =>
	'Стоимость замены масла, наличие запчастей, статус ремонта — ассистент отвечает на самые частые вопросы без участия мастера-приёмщика.';
export const website_verticals_avtoservisy_usecases_uc3_f1 = (): string =>
	'Ориентировочные цены на типовые услуги и работы';
export const website_verticals_avtoservisy_usecases_uc3_f2 = (): string => 'Статус текущего ремонта и сроки готовности';
export const website_verticals_avtoservisy_usecases_uc3_f3 = (): string => 'Часы работы, адрес и схема проезда';
export const website_verticals_avtoservisy_usecases_uc3_label = (): string => 'Частые вопросы';
export const website_verticals_avtoservisy_usecases_uc3_title = (): string =>
	'Отвечайте на типовые вопросы — мгновенно.';
export const website_verticals_avtoservisy_usecases_uc4_description = (): string =>
	'ИИ звонит клиентам, когда подходит срок замены масла, прохождения техосмотра или сезонной смены шин. Вы получаете возвратных клиентов без ручной работы.';
export const website_verticals_avtoservisy_usecases_uc4_f1 = (): string =>
	'Автоматические звонки по пробегу или календарю обслуживания';
export const website_verticals_avtoservisy_usecases_uc4_f2 = (): string =>
	'Напоминание о сезонном шиномонтаже и техосмотре';
export const website_verticals_avtoservisy_usecases_uc4_f3 = (): string =>
	'Запись на ТО прямо во время звонка-напоминания';
export const website_verticals_avtoservisy_usecases_uc4_label = (): string => 'Напоминания о сервисе';
export const website_verticals_avtoservisy_usecases_uc4_title = (): string =>
	'Напоминайте о плановом ТО — автоматически.';
export const website_verticals_byuti_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и оцените сами.';
export const website_verticals_byuti_cta_title = (): string => 'Послушайте, как ИИ записывает на маникюр.';
export const website_verticals_byuti_hero_badge = (): string => 'Для салонов красоты и SPA';
export const website_verticals_byuti_hero_subtitle = (): string =>
	'Рынок бьюти-услуг в России достиг 273 млрд рублей, при этом почти 10% салонов закрываются ежегодно. Каждый пропущенный звонок — это потерянная запись и шаг к закрытию.';
export const website_verticals_byuti_hero_title = (): string =>
	'Пока вы стрижёте — клиенты звонят. И уходят к конкурентам.';
export const website_verticals_byuti_meta_description = (): string =>
	'ИИ-ассистент для салонов красоты — автоматическая запись через YCLIENTS 24/7, напоминания и ответы на вопросы клиентов. Соответствует 152-ФЗ, сделано в России.';
export const website_verticals_byuti_meta_title = (): string =>
	'ИИ-телефонный ассистент для салонов красоты и SPA · аллоя';
export const website_verticals_byuti_nav_label = (): string => 'Бьюти';
export const website_verticals_byuti_nav_tagline = (): string => 'Ни один звонок клиента без ответа.';
export const website_verticals_byuti_roles_title = (): string => 'Ассистенты, созданные для вашего салона.';
export const website_verticals_byuti_stats_s1 = (): string => '109 тыс.';
export const website_verticals_byuti_stats_s1label = (): string =>
	'салонов красоты и парикмахерских работают в России в 2024 году';
export const website_verticals_byuti_stats_s2 = (): string => '273 млрд ₽';
export const website_verticals_byuti_stats_s2label = (): string =>
	'объём рынка бытовых услуг в сфере красоты и ухода в России в 2024 году';
export const website_verticals_byuti_stats_s3 = (): string => '9,6%';
export const website_verticals_byuti_stats_s3label = (): string =>
	'салонов красоты закрываются ежегодно — жёсткая конкуренция за каждого клиента';
export const website_verticals_byuti_stats_source = (): string =>
	'Источники: Росстат — «Бытовые услуги» 2024, BusinesStat 2025, Контур.Фокус 2024';
export const website_verticals_byuti_usecases_title = (): string => 'Что аллоя берёт на себя в вашем салоне.';
export const website_verticals_byuti_usecases_uc1_description = (): string =>
	'Клиент звонит, ИИ-ассистент проверяет свободные слоты в YCLIENTS и записывает на процедуру — без ожидания на линии, без участия администратора.';
export const website_verticals_byuti_usecases_uc1_f1 = (): string => 'Синхронизация с YCLIENTS в реальном времени';
export const website_verticals_byuti_usecases_uc1_f2 = (): string => 'Подбор мастера по специализации и доступности';
export const website_verticals_byuti_usecases_uc1_f3 = (): string => 'Подтверждение записи прямо по телефону';
export const website_verticals_byuti_usecases_uc1_label = (): string => 'Запись';
export const website_verticals_byuti_usecases_uc1_title = (): string =>
	'Записывайте клиентов — даже когда все мастера заняты.';
export const website_verticals_byuti_usecases_uc2_description = (): string =>
	'Автоматические звонки напоминают клиентам о визите заранее и предлагают перенести или отменить запись — ваше расписание всегда заполнено.';
export const website_verticals_byuti_usecases_uc2_f1 = (): string => 'Звонок-напоминание за 24 часа до визита';
export const website_verticals_byuti_usecases_uc2_f2 = (): string =>
	'Приём отмен и переносов без участия администратора';
export const website_verticals_byuti_usecases_uc2_f3 = (): string => 'Мгновенное заполнение освободившихся окон';
export const website_verticals_byuti_usecases_uc2_label = (): string => 'Напоминания';
export const website_verticals_byuti_usecases_uc2_title = (): string =>
	'Сокращайте неявки автоматическими напоминаниями.';
export const website_verticals_byuti_usecases_uc3_description = (): string =>
	'Цены, услуги, часы работы, как добраться — ассистент отвечает на самые частые вопросы, не отвлекая мастеров и администратора.';
export const website_verticals_byuti_usecases_uc3_f1 = (): string => 'Прайс-лист, описание процедур и акции';
export const website_verticals_byuti_usecases_uc3_f2 = (): string => 'Часы работы, адрес и схема проезда';
export const website_verticals_byuti_usecases_uc3_f3 = (): string =>
	'Переключение на администратора при нестандартных запросах';
export const website_verticals_byuti_usecases_uc3_label = (): string => 'Вопросы клиентов';
export const website_verticals_byuti_usecases_uc3_title = (): string => 'Отвечайте на типовые вопросы — мгновенно.';
export const website_verticals_byuti_usecases_uc4_description = (): string =>
	'После процедуры ИИ звонит клиенту, узнаёт впечатления и выявляет проблемы до того, как они станут негативным отзывом в интернете.';
export const website_verticals_byuti_usecases_uc4_f1 = (): string =>
	'Автоматический опрос удовлетворённости после визита';
export const website_verticals_byuti_usecases_uc4_f2 = (): string => 'Выявление и эскалация негативного опыта';
export const website_verticals_byuti_usecases_uc4_f3 = (): string => 'Приглашение довольных клиентов оставить отзыв';
export const website_verticals_byuti_usecases_uc4_label = (): string => 'Обратная связь';
export const website_verticals_byuti_usecases_uc4_title = (): string => 'Собирайте отзывы — после каждого визита.';
export const website_verticals_crosssell_title = (): string => 'Другие отрасли.';
export const website_verticals_internetmagaziny_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и оцените сами.';
export const website_verticals_internetmagaziny_cta_title = (): string =>
	'Послушайте, как ИИ обрабатывает звонок покупателя.';
export const website_verticals_internetmagaziny_hero_badge = (): string => 'Для интернет-магазинов';
export const website_verticals_internetmagaziny_hero_subtitle = (): string =>
	'Рынок электронной коммерции достиг 11,5 трлн рублей при 8,3 млрд заказов, но стоимость привлечения клиента выросла на 46% за год. ИИ-ассистент снижает нагрузку на колл-центр и удерживает покупателей.';
export const website_verticals_internetmagaziny_hero_title = (): string =>
	'Ваши клиенты не хотят ждать на линии — они хотят знать, где их заказ.';
export const website_verticals_internetmagaziny_meta_description = (): string =>
	'ИИ-телефонный ассистент для интернет-магазинов — статус заказа, подтверждение, возвраты и допродажи. Интеграция с RetailCRM и Bitrix24. Сделано в России.';
export const website_verticals_internetmagaziny_meta_title = (): string =>
	'ИИ-телефонный ассистент для интернет-магазинов · аллоя';
export const website_verticals_internetmagaziny_nav_label = (): string => 'Интернет-магазины';
export const website_verticals_internetmagaziny_nav_tagline = (): string => 'Ни один вопрос покупателя без ответа.';
export const website_verticals_internetmagaziny_roles_title = (): string =>
	'Ассистенты, созданные для вашего интернет-магазина.';
export const website_verticals_internetmagaziny_stats_s1 = (): string => '11,5 трлн ₽';
export const website_verticals_internetmagaziny_stats_s1label = (): string =>
	'объём интернет-торговли в России в 2025 году — рост 28% за год';
export const website_verticals_internetmagaziny_stats_s2 = (): string => '8,3 млрд';
export const website_verticals_internetmagaziny_stats_s2label = (): string =>
	'онлайн-заказов оформлено в 2025 году — на 24% больше, чем годом ранее';
export const website_verticals_internetmagaziny_stats_s3 = (): string => '+46%';
export const website_verticals_internetmagaziny_stats_s3label = (): string =>
	'рост стоимости привлечения клиента (CPA) за год — маркетинг дорожает быстрее выручки';
export const website_verticals_internetmagaziny_stats_source = (): string =>
	'Источники: АКИТ 2025, Data Insight 2025, E-Promo / Sostav — стоимость привлечения 2024';
export const website_verticals_internetmagaziny_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем интернет-магазине.';
export const website_verticals_internetmagaziny_usecases_uc1_description = (): string =>
	'Покупатели звонят, ИИ-ассистент находит заказ по номеру или телефону, сообщает статус и трек-номер — без ожидания на линии.';
export const website_verticals_internetmagaziny_usecases_uc1_f1 = (): string =>
	'Поиск заказа по номеру, телефону или ФИО клиента';
export const website_verticals_internetmagaziny_usecases_uc1_f2 = (): string =>
	'Сообщение статуса доставки и трек-номера в реальном времени';
export const website_verticals_internetmagaziny_usecases_uc1_f3 = (): string =>
	'Переключение на оператора при нестандартных ситуациях';
export const website_verticals_internetmagaziny_usecases_uc1_label = (): string => 'Статус заказа';
export const website_verticals_internetmagaziny_usecases_uc1_title = (): string =>
	'Отвечайте на «Где мой заказ?» — мгновенно.';
export const website_verticals_internetmagaziny_usecases_uc2_description = (): string =>
	'ИИ-ассистент обзванивает покупателей для подтверждения заказа, уточняет адрес и время доставки — сокращая процент отказов.';
export const website_verticals_internetmagaziny_usecases_uc2_f1 = (): string =>
	'Исходящий обзвон для подтверждения новых заказов';
export const website_verticals_internetmagaziny_usecases_uc2_f2 = (): string =>
	'Уточнение адреса, времени доставки и способа оплаты';
export const website_verticals_internetmagaziny_usecases_uc2_f3 = (): string =>
	'Автоматическое обновление статуса заказа в CRM';
export const website_verticals_internetmagaziny_usecases_uc2_label = (): string => 'Подтверждение';
export const website_verticals_internetmagaziny_usecases_uc2_title = (): string =>
	'Подтверждайте заказы — автоматически и в масштабе.';
export const website_verticals_internetmagaziny_usecases_uc3_description = (): string =>
	'Покупатель звонит с просьбой о возврате — ИИ-ассистент проверяет условия, оформляет заявку и объясняет дальнейшие шаги.';
export const website_verticals_internetmagaziny_usecases_uc3_f1 = (): string =>
	'Проверка условий возврата по политике магазина';
export const website_verticals_internetmagaziny_usecases_uc3_f2 = (): string =>
	'Оформление заявки на возврат или обмен товара';
export const website_verticals_internetmagaziny_usecases_uc3_f3 = (): string =>
	'Информирование о сроках возврата средств';
export const website_verticals_internetmagaziny_usecases_uc3_label = (): string => 'Возвраты';
export const website_verticals_internetmagaziny_usecases_uc3_title = (): string =>
	'Обрабатывайте возвраты и обмены — без очередей.';
export const website_verticals_internetmagaziny_usecases_uc4_description = (): string =>
	'ИИ-ассистент проводит исходящие кампании с персональными предложениями — сопутствующие товары, акции, повторные покупки.';
export const website_verticals_internetmagaziny_usecases_uc4_f1 = (): string =>
	'Персонализированные предложения на основе истории заказов';
export const website_verticals_internetmagaziny_usecases_uc4_f2 = (): string =>
	'Информирование об акциях и скидках по сегментам';
export const website_verticals_internetmagaziny_usecases_uc4_f3 = (): string =>
	'Фиксация интереса и передача клиентов менеджерам';
export const website_verticals_internetmagaziny_usecases_uc4_label = (): string => 'Допродажи';
export const website_verticals_internetmagaziny_usecases_uc4_title = (): string =>
	'Увеличивайте средний чек — с каждым звонком.';
export const website_verticals_kliniki_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и услышьте, как это работает.';
export const website_verticals_kliniki_cta_title = (): string => 'Оцените разницу — за 30 секунд.';
export const website_verticals_kliniki_hero_badge = (): string => 'Для клиник и стоматологий';
export const website_verticals_kliniki_hero_subtitle = (): string =>
	'Рынок платной медицины достиг 1,57 трлн рублей, но 17% обращений теряется из-за пропущенных звонков, а дефицит медперсонала превышает 86 000 человек.';
export const website_verticals_kliniki_hero_title = (): string =>
	'Ваши администраторы не справляются с потоком звонков. ИИ — справится.';
export const website_verticals_kliniki_meta_description = (): string =>
	'ИИ-телефонный ассистент для клиник и стоматологий — запись на приём 24/7 через YCLIENTS, напоминания и сбор данных пациентов до визита. Соответствует 152-ФЗ, сделано в России.';
export const website_verticals_kliniki_meta_title = (): string =>
	'ИИ-телефонный ассистент для клиник и стоматологий · аллоя';
export const website_verticals_kliniki_nav_label = (): string => 'Медицина';
export const website_verticals_kliniki_nav_tagline = (): string => 'Ни один звонок пациента без ответа.';
export const website_verticals_kliniki_roles_title = (): string => 'Ассистенты, созданные для вашей клиники.';
export const website_verticals_kliniki_stats_s1 = (): string => '17%';
export const website_verticals_kliniki_stats_s1label = (): string =>
	'обращений в частные клиники теряется из-за пропущенных и необработанных звонков';
export const website_verticals_kliniki_stats_s2 = (): string => '1,57 трлн ₽';
export const website_verticals_kliniki_stats_s2label = (): string =>
	'объём рынка платных медицинских услуг в России в 2024 году';
export const website_verticals_kliniki_stats_s3 = (): string => '86 000+';
export const website_verticals_kliniki_stats_s3label = (): string => 'дефицит врачей и среднего медперсонала в России';
export const website_verticals_kliniki_stats_source = (): string =>
	'Источники: Callibri — аналитика медицинских клиник 2024, НРА / Росстат 2024, Минздрав РФ 2025';
export const website_verticals_kliniki_usecases_title = (): string => 'Что аллоя берёт на себя в вашей клинике.';
export const website_verticals_kliniki_usecases_uc1_description = (): string =>
	'Пациент звонит — ИИ-ассистент проверяет расписание, подбирает удобное время и записывает на приём. Без ожидания на линии, без участия администратора.';
export const website_verticals_kliniki_usecases_uc1_f1 = (): string =>
	'Проверка и бронирование свободных слотов в реальном времени';
export const website_verticals_kliniki_usecases_uc1_f2 = (): string => 'Подбор врача по специализации и загруженности';
export const website_verticals_kliniki_usecases_uc1_f3 = (): string => 'Подтверждение записи и отправка SMS с деталями';
export const website_verticals_kliniki_usecases_uc1_label = (): string => 'Запись на приём';
export const website_verticals_kliniki_usecases_uc1_title = (): string => 'Записывайте пациентов — круглосуточно.';
export const website_verticals_kliniki_usecases_uc2_description = (): string =>
	'Часы работы, как добраться, подготовка к процедуре, направления — ассистент мгновенно отвечает на типовые вопросы пациентов.';
export const website_verticals_kliniki_usecases_uc2_f1 = (): string => 'Расписание приёма, адрес и схема проезда';
export const website_verticals_kliniki_usecases_uc2_f2 = (): string =>
	'Информация о подготовке к анализам и процедурам';
export const website_verticals_kliniki_usecases_uc2_f3 = (): string =>
	'Переключение на дежурного врача при экстренных случаях';
export const website_verticals_kliniki_usecases_uc2_label = (): string => 'Вопросы пациентов';
export const website_verticals_kliniki_usecases_uc2_title = (): string => 'Отвечайте на частые вопросы — мгновенно.';
export const website_verticals_kliniki_usecases_uc3_description = (): string =>
	'Автоматические звонки напоминают пациентам о визите и сокращают неявки, которые обходятся клиникам в миллионы рублей ежегодно.';
export const website_verticals_kliniki_usecases_uc3_f1 = (): string => 'Звонки-напоминания за 24 и за 2 часа до приёма';
export const website_verticals_kliniki_usecases_uc3_f2 = (): string => 'Приём отмен и запись из листа ожидания';
export const website_verticals_kliniki_usecases_uc3_f3 = (): string =>
	'Мгновенное перераспределение освободившихся слотов';
export const website_verticals_kliniki_usecases_uc3_label = (): string => 'Напоминания';
export const website_verticals_kliniki_usecases_uc3_title = (): string =>
	'Сокращайте неявки автоматическими напоминаниями.';
export const website_verticals_kliniki_usecases_uc4_description = (): string =>
	'Полис ОМС/ДМС, аллергии, хронические заболевания — ассистент собирает необходимые данные до визита и передаёт врачу.';
export const website_verticals_kliniki_usecases_uc4_f1 = (): string => 'Сбор данных полиса и паспорта пациента';
export const website_verticals_kliniki_usecases_uc4_f2 = (): string =>
	'Фиксация симптомов, аллергий и принимаемых препаратов';
export const website_verticals_kliniki_usecases_uc4_f3 = (): string =>
	'Структурированная сводка данных пациента врачу до приёма';
export const website_verticals_kliniki_usecases_uc4_label = (): string => 'Сбор данных';
export const website_verticals_kliniki_usecases_uc4_title = (): string => 'Собирайте данные пациентов до визита.';
export const website_verticals_nedvizhimost_cta_subtitle = (): string =>
	'Послушайте, как ассистент квалифицирует клиента за 30 секунд. Без контракта, без платы за настройку.';
export const website_verticals_nedvizhimost_cta_title = (): string =>
	'Превратите входящий звонок в сделку. Попробуйте.';
export const website_verticals_nedvizhimost_hero_badge = (): string => 'Для застройщиков и агентств недвижимости';
export const website_verticals_nedvizhimost_hero_subtitle = (): string =>
	'82,5% звонков в отдел продаж не доходят до менеджера, продажи жилья упали на 22%, а 69% новостроек не распродано. ИИ-ассистент квалифицирует каждый звонок и передаёт данные прямо в CRM.';
export const website_verticals_nedvizhimost_hero_title = (): string =>
	'Не теряйте клиентов — квалифицируйте их с первого звонка.';
export const website_verticals_nedvizhimost_meta_description = (): string =>
	'ИИ-телефонный ассистент для застройщиков и агентств недвижимости — автоматическая квалификация клиентов, ответы на вопросы по объектам, запись на просмотры и интеграция с AmoCRM. Соответствует 152-ФЗ.';
export const website_verticals_nedvizhimost_meta_title = (): string =>
	'ИИ-телефонный ассистент для застройщиков и агентств недвижимости · аллоя';
export const website_verticals_nedvizhimost_nav_label = (): string => 'Недвижимость';
export const website_verticals_nedvizhimost_nav_tagline = (): string =>
	'Каждый звонок — квалифицированный клиент в CRM.';
export const website_verticals_nedvizhimost_roles_title = (): string =>
	'Ассистенты, созданные для вашего отдела продаж.';
export const website_verticals_nedvizhimost_stats_s1 = (): string => '82,5%';
export const website_verticals_nedvizhimost_stats_s1label = (): string =>
	'звонков в отдел продаж недвижимости остаются без ответа по данным коллтрекинга';
export const website_verticals_nedvizhimost_stats_s2 = (): string => '4,7 трлн ₽';
export const website_verticals_nedvizhimost_stats_s2label = (): string =>
	'продано жилья в 2025 году — на 22% меньше, чем годом ранее. Борьба за каждого покупателя';
export const website_verticals_nedvizhimost_stats_s3 = (): string => '69%';
export const website_verticals_nedvizhimost_stats_s3label = (): string =>
	'новостроек в регионах не распродано — срок экспозиции вырос до 2,8 года';
export const website_verticals_nedvizhimost_stats_source = (): string =>
	'Источники: Callibri — коллтрекинг недвижимости 2024, ДОМ.РФ — итоги рынка жилья 2025, MACON / ЕРЗ.РФ — нераспроданные новостройки 2025';
export const website_verticals_nedvizhimost_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем отделе продаж.';
export const website_verticals_nedvizhimost_usecases_uc1_description = (): string =>
	'ИИ-ассистент принимает звонок, выясняет бюджет, готовность к ипотеке и предпочтения по району — и передаёт структурированную карточку клиента в AmoCRM или Битрикс24.';
export const website_verticals_nedvizhimost_usecases_uc1_f1 = (): string =>
	'Выяснение бюджета и источника финансирования';
export const website_verticals_nedvizhimost_usecases_uc1_f2 = (): string =>
	'Определение предпочтений по району и типу жилья';
export const website_verticals_nedvizhimost_usecases_uc1_f3 = (): string =>
	'Автоматическая передача клиента в CRM через интеграцию';
export const website_verticals_nedvizhimost_usecases_uc1_label = (): string => 'Квалификация клиентов';
export const website_verticals_nedvizhimost_usecases_uc1_title = (): string =>
	'Квалифицируйте каждый звонок — автоматически.';
export const website_verticals_nedvizhimost_usecases_uc2_description = (): string =>
	'Наличие квартир, планировки, цены за квадратный метр, условия ипотеки — ассистент мгновенно отвечает на вопросы по вашим объектам.';
export const website_verticals_nedvizhimost_usecases_uc2_f1 = (): string =>
	'Информация о наличии квартир и свободных планировках';
export const website_verticals_nedvizhimost_usecases_uc2_f2 = (): string => 'Актуальные цены и условия рассрочки';
export const website_verticals_nedvizhimost_usecases_uc2_f3 = (): string => 'Ход строительства и сроки сдачи';
export const website_verticals_nedvizhimost_usecases_uc2_label = (): string => 'Вопросы по объектам';
export const website_verticals_nedvizhimost_usecases_uc2_title = (): string =>
	'Отвечайте на вопросы по объектам — без ожидания на линии.';
export const website_verticals_nedvizhimost_usecases_uc3_description = (): string =>
	'Клиент хочет посмотреть квартиру — ассистент подбирает удобное время, записывает на просмотр и отправляет подтверждение.';
export const website_verticals_nedvizhimost_usecases_uc3_f1 = (): string => 'Подбор удобного времени для визита';
export const website_verticals_nedvizhimost_usecases_uc3_f2 = (): string =>
	'Запись на просмотр с учётом графика менеджера';
export const website_verticals_nedvizhimost_usecases_uc3_f3 = (): string =>
	'Автоматическое подтверждение и напоминание';
export const website_verticals_nedvizhimost_usecases_uc3_label = (): string => 'Запись на просмотр';
export const website_verticals_nedvizhimost_usecases_uc3_title = (): string =>
	'Записывайте на просмотры — круглосуточно.';
export const website_verticals_nedvizhimost_usecases_uc4_description = (): string =>
	'После первого контакта ассистент перезванивает клиенту, уточняет интерес, напоминает об акциях и продвигает сделку по воронке.';
export const website_verticals_nedvizhimost_usecases_uc4_f1 = (): string =>
	'Автоматические повторные звонки по расписанию';
export const website_verticals_nedvizhimost_usecases_uc4_f2 = (): string =>
	'Информирование об акциях и спецпредложениях';
export const website_verticals_nedvizhimost_usecases_uc4_f3 = (): string => 'Обновление статуса сделки в CRM';
export const website_verticals_nedvizhimost_usecases_uc4_label = (): string => 'Дожим и повторные звонки';
export const website_verticals_nedvizhimost_usecases_uc4_title = (): string =>
	'Продвигайте сделки — не упуская ни одного клиента.';
export const website_verticals_obrazovanie_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и услышьте сами.';
export const website_verticals_obrazovanie_cta_title = (): string => 'Оцените разницу — за 30 секунд.';
export const website_verticals_obrazovanie_hero_badge = (): string => 'Для онлайн-школ и инфобизнеса';
export const website_verticals_obrazovanie_hero_subtitle = (): string =>
	'Рынок EdTech достиг 149 млрд ₽, но рост замедлился с 32% до 12% за два года, а 8,1 млн студентов выбирают между десятками школ. Голосовой ИИ-ассистент выделит вас среди конкурентов.';
export const website_verticals_obrazovanie_hero_title = (): string =>
	'Ваши менеджеры не успевают обзвонить 1 000 клиентов за час. А аллоя — успевает.';
export const website_verticals_obrazovanie_meta_description = (): string =>
	'Голосовой ИИ-ассистент для онлайн-образования — квалификация клиентов, напоминания о вебинарах, онбординг студентов и сбор обратной связи. Интеграция с amoCRM и Bitrix24.';
export const website_verticals_obrazovanie_meta_title = (): string =>
	'ИИ-телефонный ассистент для онлайн-школ и EdTech · аллоя';
export const website_verticals_obrazovanie_nav_label = (): string => 'Образование';
export const website_verticals_obrazovanie_nav_tagline = (): string =>
	'Каждый клиент обработан, каждый студент на связи.';
export const website_verticals_obrazovanie_roles_title = (): string => 'Ассистенты, созданные для онлайн-образования.';
export const website_verticals_obrazovanie_stats_s1 = (): string => '149 млрд ₽';
export const website_verticals_obrazovanie_stats_s1label = (): string => 'объём российского рынка EdTech в 2024 году';
export const website_verticals_obrazovanie_stats_s2 = (): string => '32% → 12%';
export const website_verticals_obrazovanie_stats_s2label = (): string =>
	'темпы роста EdTech замедлились с 32% до 12% за два года — конкуренция обостряется';
export const website_verticals_obrazovanie_stats_s3 = (): string => '8,1 млн';
export const website_verticals_obrazovanie_stats_s3label = (): string =>
	'человек обучаются на онлайн-курсах в России — каждый пятый пользователь интернета';
export const website_verticals_obrazovanie_stats_source = (): string =>
	'Источники: Smart Ranking 2025, Коммерсантъ / Smart Ranking — рост EdTech 2025, Forbes / EdTech Club 2024';
export const website_verticals_obrazovanie_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашей онлайн-школе.';
export const website_verticals_obrazovanie_usecases_uc1_description = (): string =>
	'ИИ-ассистент звонит новым клиентам в течение минуты после заявки, выясняет потребности и передаёт горячих клиентов менеджеру — пока интерес не остыл.';
export const website_verticals_obrazovanie_usecases_uc1_f1 = (): string =>
	'Исходящий обзвон клиентов в течение 60 секунд после заявки';
export const website_verticals_obrazovanie_usecases_uc1_f2 = (): string =>
	'Квалификация по бюджету, целям и срокам обучения';
export const website_verticals_obrazovanie_usecases_uc1_f3 = (): string =>
	'Мгновенная передача горячих клиентов в отдел продаж';
export const website_verticals_obrazovanie_usecases_uc1_label = (): string => 'Квалификация клиентов';
export const website_verticals_obrazovanie_usecases_uc1_title = (): string =>
	'Обрабатывайте тысячи заявок — без очереди.';
export const website_verticals_obrazovanie_usecases_uc2_description = (): string =>
	'Ассистент обзванивает зарегистрированных участников за сутки и за 15 минут до старта вебинара, подтверждает участие и отправляет ссылку для подключения.';
export const website_verticals_obrazovanie_usecases_uc2_f1 = (): string =>
	'Автоматические звонки за 24 часа и за 15 минут до начала';
export const website_verticals_obrazovanie_usecases_uc2_f2 = (): string =>
	'Подтверждение участия и отправка ссылки на подключение';
export const website_verticals_obrazovanie_usecases_uc2_f3 = (): string =>
	'Обработка переносов и повторная регистрация';
export const website_verticals_obrazovanie_usecases_uc2_label = (): string => 'Напоминания о вебинарах';
export const website_verticals_obrazovanie_usecases_uc2_title = (): string =>
	'Заполняйте вебинарные комнаты — без пропусков.';
export const website_verticals_obrazovanie_usecases_uc3_description = (): string =>
	'После оплаты ассистент звонит новому студенту, помогает разобраться с платформой, напоминает о расписании первых занятий и отвечает на организационные вопросы.';
export const website_verticals_obrazovanie_usecases_uc3_f1 = (): string =>
	'Приветственный звонок с инструкцией по входу на платформу';
export const website_verticals_obrazovanie_usecases_uc3_f2 = (): string =>
	'Напоминание о расписании первых уроков и сроках';
export const website_verticals_obrazovanie_usecases_uc3_f3 = (): string => 'Ответы на типовые организационные вопросы';
export const website_verticals_obrazovanie_usecases_uc3_label = (): string => 'Зачисление и онбординг';
export const website_verticals_obrazovanie_usecases_uc3_title = (): string => 'Сопровождайте студентов с первого дня.';
export const website_verticals_obrazovanie_usecases_uc4_description = (): string =>
	'ИИ-ассистент проводит телефонные опросы после завершения модуля или курса, собирает оценку NPS и фиксирует конкретные замечания для улучшения продукта.';
export const website_verticals_obrazovanie_usecases_uc4_f1 = (): string =>
	'Автоматический обзвон по завершении модуля или курса';
export const website_verticals_obrazovanie_usecases_uc4_f2 = (): string => 'Сбор оценки NPS и развёрнутых комментариев';
export const website_verticals_obrazovanie_usecases_uc4_f3 = (): string =>
	'Структурированная передача результатов в CRM';
export const website_verticals_obrazovanie_usecases_uc4_label = (): string => 'Обратная связь и NPS';
export const website_verticals_obrazovanie_usecases_uc4_title = (): string =>
	'Узнавайте мнение студентов — в масштабе.';
export const website_verticals_oteli_cta_subtitle = (): string =>
	'Послушайте, как ИИ обрабатывает звонки гостей вашего отеля. Без контракта, без платы за настройку.';
export const website_verticals_oteli_cta_title = (): string =>
	'Переведите ресепшн на автопилот — попробуйте прямо сейчас.';
export const website_verticals_oteli_hero_badge = (): string => 'Для отелей и курортов';
export const website_verticals_oteli_hero_subtitle = (): string =>
	'92,8 млн гостей разместились в российских отелях за 2025 год, а рынок вырос до 242 млн ночёвок. Ваш телефон звонит чаще, чем ресепшн успевает отвечать. ИИ-ассистент не пропустит ни одного звонка.';
export const website_verticals_oteli_hero_title = (): string =>
	'92,8 млн гостей в год — и каждый звонит с вопросами. Кто ответит?';
export const website_verticals_oteli_meta_description = (): string =>
	'ИИ-телефонный ассистент для отелей и курортов — автоматическое бронирование, ответы на вопросы гостей, напоминания о заезде и опросы удовлетворённости. Интеграция с Bnovo. Соответствует 152-ФЗ.';
export const website_verticals_oteli_meta_title = (): string => 'ИИ-телефонный ассистент для отелей и курортов · аллоя';
export const website_verticals_oteli_nav_label = (): string => 'Отели';
export const website_verticals_oteli_nav_tagline = (): string => 'Ни один звонок гостя без ответа.';
export const website_verticals_oteli_roles_title = (): string => 'Ассистенты, созданные для вашего отеля.';
export const website_verticals_oteli_stats_s1 = (): string => '92,8 млн';
export const website_verticals_oteli_stats_s1label = (): string =>
	'гостей разместились в российских отелях за 2025 год — рост на 4,1% к предыдущему году';
export const website_verticals_oteli_stats_s2 = (): string => '242 млн';
export const website_verticals_oteli_stats_s2label = (): string =>
	'ночёвок зафиксировано в средствах размещения России — рост на 10% за год';
export const website_verticals_oteli_stats_s3 = (): string => '1,16 трлн ₽';
export const website_verticals_oteli_stats_s3label = (): string =>
	'совокупный доход гостиничного сектора России в 2025 году — рост на 11,7%';
export const website_verticals_oteli_stats_source = (): string =>
	'Источники: Росстат, данные о гостиничном секторе 2025; Bnovo / BusinesStat, рынок гостиничных услуг 2025';
export const website_verticals_oteli_usecases_title = (): string => 'Что аллоя берёт на себя в вашем отеле.';
export const website_verticals_oteli_usecases_uc1_description = (): string =>
	'Гости звонят, чтобы узнать наличие номеров, забронировать или изменить бронирование — ИИ-ассистент обрабатывает запросы днём и ночью.';
export const website_verticals_oteli_usecases_uc1_f1 = (): string =>
	'Проверка наличия номеров и тарифов в реальном времени';
export const website_verticals_oteli_usecases_uc1_f2 = (): string =>
	'Бронирование, изменение или отмена через интеграцию с Bnovo';
export const website_verticals_oteli_usecases_uc1_f3 = (): string =>
	'Мгновенная отправка подтверждения бронирования гостю';
export const website_verticals_oteli_usecases_uc1_label = (): string => 'Бронирование';
export const website_verticals_oteli_usecases_uc1_title = (): string => 'Обрабатывайте бронирования — круглосуточно.';
export const website_verticals_oteli_usecases_uc2_description = (): string =>
	'Бассейн подогревается? Можно с собакой? Как добраться? ИИ-ассистент мгновенно отвечает на типовые вопросы гостей из базы знаний отеля.';
export const website_verticals_oteli_usecases_uc2_f1 = (): string =>
	'Информация об удобствах — бассейн, спа, завтрак, парковка';
export const website_verticals_oteli_usecases_uc2_f2 = (): string =>
	'Правила проживания — размещение с животными, детские кроватки, ранний заезд';
export const website_verticals_oteli_usecases_uc2_f3 = (): string => 'Маршрут до отеля, ориентиры и трансфер';
export const website_verticals_oteli_usecases_uc2_label = (): string => 'Вопросы гостей';
export const website_verticals_oteli_usecases_uc2_title = (): string => 'Отвечайте на частые вопросы — мгновенно.';
export const website_verticals_oteli_usecases_uc3_description = (): string =>
	'ИИ-ассистент автоматически звонит гостям с напоминаниями о заезде, выезде и деталях проживания — точно в срок.';
export const website_verticals_oteli_usecases_uc3_f1 = (): string =>
	'Напоминание о предстоящем заезде с деталями бронирования';
export const website_verticals_oteli_usecases_uc3_f2 = (): string =>
	'Уведомление о времени выезда и возможности продления';
export const website_verticals_oteli_usecases_uc3_f3 = (): string =>
	'Информирование об оплаченных услугах и экскурсиях';
export const website_verticals_oteli_usecases_uc3_label = (): string => 'Заезд и выезд';
export const website_verticals_oteli_usecases_uc3_title = (): string =>
	'Напоминайте о заезде и выезде — автоматически.';
export const website_verticals_oteli_usecases_uc4_description = (): string =>
	'После выезда ИИ-ассистент звонит гостю для сбора обратной связи и оперативного решения проблем до появления негативных отзывов.';
export const website_verticals_oteli_usecases_uc4_f1 = (): string =>
	'Сбор оценок удовлетворённости и развёрнутой обратной связи';
export const website_verticals_oteli_usecases_uc4_f2 = (): string =>
	'Выявление негативного опыта для немедленного исправления';
export const website_verticals_oteli_usecases_uc4_f3 = (): string =>
	'Приглашение к повторному визиту с персональным предложением';
export const website_verticals_oteli_usecases_uc4_label = (): string => 'Опросы после проживания';
export const website_verticals_oteli_usecases_uc4_title = (): string =>
	'Собирайте отзывы — до того, как они появятся на Яндекс Картах.';
export const website_verticals_restorany_cta_subtitle = (): string =>
	'Без контракта, без платы за настройку. Позвоните и оцените сами.';
export const website_verticals_restorany_cta_title = (): string =>
	'Послушайте, как аллоя принимает бронь — за 30 секунд.';
export const website_verticals_restorany_hero_badge = (): string => 'Для ресторанов и доставки';
export const website_verticals_restorany_hero_subtitle = (): string =>
	'Рынок общепита достиг 4,29 трлн рублей при 211 тысячах заведений, но 25% из них испытывают острый кадровый дефицит. Хостес не успевает — гости уходят к конкурентам. Есть способ лучше.';
export const website_verticals_restorany_hero_title = (): string =>
	'Пятничный вечер не должен звучать короткими гудками.';
export const website_verticals_restorany_meta_description = (): string =>
	'ИИ-телефонный ассистент для ресторанов — автоматическое бронирование столиков, ответы на вопросы по меню, подтверждение доставки и организация банкетов. Интеграция с iiko.';
export const website_verticals_restorany_meta_title = (): string =>
	'ИИ-телефонный ассистент для ресторанов и доставки · аллоя';
export const website_verticals_restorany_nav_label = (): string => 'Рестораны';
export const website_verticals_restorany_nav_tagline = (): string => 'Ни один звонок гостя без ответа.';
export const website_verticals_restorany_roles_title = (): string => 'Ассистенты, созданные для вашего ресторана.';
export const website_verticals_restorany_stats_s1 = (): string => '211 800';
export const website_verticals_restorany_stats_s1label = (): string =>
	'заведений общепита работает в России по итогам 2025 года';
export const website_verticals_restorany_stats_s2 = (): string => '25%';
export const website_verticals_restorany_stats_s2label = (): string =>
	'заведений общепита испытывают кадровый дефицит — не хватает поваров, официантов и хостес';
export const website_verticals_restorany_stats_s3 = (): string => '4,29 трлн ₽';
export const website_verticals_restorany_stats_s3label = (): string =>
	'оборот российского рынка кафе и ресторанов в 2025 году';
export const website_verticals_restorany_stats_source = (): string =>
	'Источники: Контур.Фокус / РИА Новости 2026, Коммерсантъ — кадровый дефицит в HoReCa 2025, BusinesStat / TAdviser 2025';
export const website_verticals_restorany_usecases_title = (): string => 'Что аллоя берёт на себя в вашем ресторане.';
export const website_verticals_restorany_usecases_uc1_description = (): string =>
	'Гости звонят, ИИ-ассистент уточняет дату, время и количество персон, проверяет свободные столы и подтверждает бронь — без ожидания на линии.';
export const website_verticals_restorany_usecases_uc1_f1 = (): string =>
	'Проверка доступности столиков в реальном времени';
export const website_verticals_restorany_usecases_uc1_f2 = (): string =>
	'Учёт предпочтений гостя: зал, терраса, детский стульчик';
export const website_verticals_restorany_usecases_uc1_f3 = (): string =>
	'Подтверждение и напоминание о брони по телефону';
export const website_verticals_restorany_usecases_uc1_label = (): string => 'Бронирование';
export const website_verticals_restorany_usecases_uc1_title = (): string => 'Бронируйте столики — круглосуточно.';
export const website_verticals_restorany_usecases_uc2_description = (): string =>
	'Веганские блюда, аллергены, состав, калорийность — ассистент отвечает на основе загруженного меню и базы знаний ресторана.';
export const website_verticals_restorany_usecases_uc2_f1 = (): string =>
	'Ответы о составе, аллергенах и диетических опциях';
export const website_verticals_restorany_usecases_uc2_f2 = (): string =>
	'Информация об актуальном меню и сезонных предложениях';
export const website_verticals_restorany_usecases_uc2_f3 = (): string =>
	'Переключение на менеджера при нестандартных запросах';
export const website_verticals_restorany_usecases_uc2_label = (): string => 'Вопросы по меню';
export const website_verticals_restorany_usecases_uc2_title = (): string => 'Отвечайте на вопросы о меню — мгновенно.';
export const website_verticals_restorany_usecases_uc3_description = (): string =>
	'ИИ-ассистент обзванивает клиентов для подтверждения заказа, уточняет адрес и время доставки, сокращая отказы и ошибки курьеров.';
export const website_verticals_restorany_usecases_uc3_f1 = (): string =>
	'Исходящий обзвон для подтверждения каждого заказа';
export const website_verticals_restorany_usecases_uc3_f2 = (): string =>
	'Уточнение адреса, подъезда, домофона и времени';
export const website_verticals_restorany_usecases_uc3_f3 = (): string =>
	'Передача подтверждённых данных в систему доставки';
export const website_verticals_restorany_usecases_uc3_label = (): string => 'Подтверждение доставки';
export const website_verticals_restorany_usecases_uc3_title = (): string =>
	'Подтверждайте заказы на доставку — автоматически.';
export const website_verticals_restorany_usecases_uc4_description = (): string =>
	'Корпоративы, свадьбы, дни рождения — ассистент собирает все детали мероприятия по телефону и передаёт готовую заявку менеджеру.';
export const website_verticals_restorany_usecases_uc4_f1 = (): string =>
	'Сбор даты, формата и количества гостей мероприятия';
export const website_verticals_restorany_usecases_uc4_f2 = (): string => 'Уточнение бюджета и пожеланий по меню';
export const website_verticals_restorany_usecases_uc4_f3 = (): string =>
	'Формирование структурированной заявки для менеджера';
export const website_verticals_restorany_usecases_uc4_label = (): string => 'Банкеты';
export const website_verticals_restorany_usecases_uc4_title = (): string =>
	'Принимайте заявки на банкеты — без участия менеджера.';
export const website_verticals_sources_label = (): string => 'Источники: ';
export const whisper_inputlabel = (): string => 'Сообщение подсказки';
export const whisper_label = (): string => 'Подсказка';
export const whisper_placeholder = (): string => 'Подсказать ассистенту...';
export const whisper_presets_askrepeat = (): string => 'Попросить повторить';
export const whisper_presets_askrepeatinstruction = (): string =>
	'Попросите звонящего повторить то, что он только что сказал — возможно, вы неправильно поняли';
export const whisper_presets_concise = (): string => 'Короче';
export const whisper_presets_conciseinstruction = (): string => 'Отвечайте короче и по существу';
export const whisper_presets_slowdown = (): string => 'Помедленнее';
export const whisper_presets_slowdowninstruction = (): string =>
	'Говорите медленнее и делайте паузы между предложениями, чтобы дать звонящему время осмыслить';
export const whisper_presets_transfer = (): string => 'Перевести на человека';
export const whisper_presets_transferinstruction = (): string => 'Переведите этот звонок на живого оператора';
export const whisper_presets_wrapup = (): string => 'Завершить';
export const whisper_presets_wrapupinstruction = (): string => 'Вежливо завершите разговор и закончите звонок';
export const whisper_send = (): string => 'Отправить';
