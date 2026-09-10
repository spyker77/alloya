import { plural } from './plural';
import { common_calls_count } from './messages-shared';

export const assistants_analytics_analyzed = (p: { count: number }): string =>
	`${p.count} ${plural(p.count, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонков' })} проанализировано`;
export const assistants_analytics_avgcostpercall = (): string => 'Средняя стоимость звонка';
export const assistants_analytics_avgduration = (): string => 'Среднее время звонка';
export const assistants_analytics_callvolume = (): string => 'Количество звонков';
export const assistants_analytics_completed = (): string => 'завершено';
export const assistants_analytics_costsummary = (): string => 'Расходы';
export const assistants_analytics_costsummarydesc = (): string => 'Использование и расходы по этому ассистенту.';
export const assistants_analytics_errors = (): string => 'ошибок';
export const assistants_analytics_mixed = (): string => 'Смешанное';
export const assistants_analytics_mostlypositive = (): string => 'В основном позитивное';
export const assistants_analytics_needsattention = (): string => 'Требует внимания';
export const assistants_analytics_nodata = (): string =>
	'Данных пока нет. Совершите несколько звонков с этим ассистентом, чтобы увидеть показатели эффективности.';
export const assistants_analytics_recentcalls = (): string => 'Последние звонки';
export const assistants_analytics_recentcallsdesc = (): string => 'Последние звонки, обработанные этим ассистентом.';
export const assistants_analytics_recentcallsempty = (): string => 'У этого ассистента пока нет звонков';
export const assistants_analytics_sentiment = (): string => 'Настроение';
export const assistants_analytics_title = (): string => 'Обзор эффективности';
export const assistants_analytics_titledesc = (): string => 'Ключевые показатели этого ассистента.';
export const assistants_avatar_createuploadfailed = (): string =>
	'Ассистент создан, но фото не удалось загрузить. Добавьте его на странице ассистента.';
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
export const assistants_learning_call = (): string => 'Открыть исходный звонок';
export const assistants_learning_emptydesc = (): string =>
	'Когда ассистент найдёт новое полезное правило, оно появится здесь.';
export const assistants_learning_emptyfiltered = (): string => 'С таким статусом правил пока нет.';
export const assistants_learning_emptytitle = (): string => 'Пока без изменений';
export const assistants_learning_offtitle = (): string => 'Самообучение выключено';
export const assistants_learning_offdesc = (): string =>
	'Ассистент не будет предлагать улучшения по итогам звонков. Включите самообучение в профиле — раздел «Дополнительно».';
export const assistants_learning_offcta = (): string => 'Включить';
export const assistants_learning_revert = (): string => 'Отменить правило';
export const assistants_learning_restore = (): string => 'Вернуть в работу';
export const assistants_learning_revertfailed = (): string => 'Не удалось изменить правило';
export const assistants_learning_status_active = (): string => 'Применено';
export const assistants_learning_status_reverted = (): string => 'Отменено';
export const assistants_learning_titledesc = (): string => 'Правила, которые ассистент вывел из звонков.';
export const assistants_learning_title = (): string => 'История обучения';
export const assistants_learning_today = (): string => 'Сегодня';
export const assistants_learning_yesterday = (): string => 'Вчера';
export const assistants_editassistant = (): string => 'Настроить ассистента';
export const assistants_editassistantdesc = (): string => 'Настройте голос, знания и поведение.';
export const assistants_features_callanalytics = (): string => 'Аналитика звонков';
export const assistants_features_callanalyticsdesc = (): string => 'Отслеживание показателей и расшифровок.';
export const assistants_features_customvoice = (): string => 'Выбор голоса';
export const assistants_features_customvoicedesc = (): string => 'Выбирайте из множества ИИ-голосов.';
export const assistants_features_smartconversations = (): string => 'Умные разговоры';
export const assistants_features_smartconversationsdesc = (): string => 'Естественный голосовой ИИ в реальном времени.';
export const assistants_filters_searchplaceholder = (): string => 'Поиск по имени...';
export const assistants_form_advancedoptions = (): string => 'Дополнительно';
export const assistants_form_advancedoptionsdesc = (): string =>
	'Тонкая настройка поведения и возможностей ассистента.';
export const assistants_form_amplua_evil = (): string => 'Раздражённое';
export const assistants_form_amplua_friendly = (): string => 'Дружелюбное';
export const assistants_form_amplua_good = (): string => 'Радостное';
export const assistants_form_amplua_neutral = (): string => 'Нейтральное';
export const assistants_form_amplua_strict = (): string => 'Строгое';
export const assistants_form_amplua_whisper = (): string => 'Шёпот';
export const assistants_form_basicinfo = (): string => 'Об ассистенте';
export const assistants_form_basicinfodesc = (): string => 'Личность и характер ассистента.';
export const assistants_form_consentmessagerequired = (): string =>
	'Введите сообщение о согласии на запись или отключите запись разговора.';
export const assistants_form_description = (): string => 'Зона ответственности';
export const assistants_form_descriptionplaceholder = (): string =>
	'Например: запись на приём, перенос и отмена визитов';
export const calls_handover_failed_label = (): string => 'Перевод не удался';
export const calls_handover_failed_note = (): string => 'Звонок не был передан человеку';
export const calls_handover_label = (): string => 'Перевод';
export const calls_handover_live = (): string => 'Сейчас говорит человек';
export const calls_handover_seek = (): string => 'Перемотать к моменту перевода';
export const calls_handover_teammate_label = (): string => 'Передано';
export const calls_handover_teammate_note = (): string => 'Дальше отвечает другой ассистент';
export const verify_banner_heading = (): string => 'Подтвердите адрес почты';
export const verify_banner_body = (p: { email: string }): string =>
	`Мы отправили письмо на ${p.email}. Пока адрес не подтверждён, звонки на реальные номера, аренда номеров и оплата недоступны.`;
export const verify_banner_cta = (): string => 'Отправить письмо ещё раз';
export const verify_banner_sending = (): string => 'Отправляем…';
export const verify_banner_sent = (): string => 'Письмо отправлено — проверьте почту.';
export const verify_banner_failed = (): string => 'Не удалось отправить письмо. Попробуйте ещё раз через минуту.';
export const calls_handover_transcribed = (): string => 'Дальше — разговор с человеком';
export const calls_speaker_operator = (): string => 'Сотрудник';
export const calls_detail_calderror = (p: { error: string }): string => `Звонок завершился с ошибкой: ${p.error}`;
export const assistants_form_promptplaceholderwarning = (): string =>
	'В инструкции остались незаполненные поля («ЗАПОЛНИТЕ перед запуском»). Ассистент не станет спрашивать их у звонящего — он просто не сможет ответить на такие вопросы.';
export const assistants_form_enablerecording = (): string => 'Включить запись разговора';
export const assistants_form_firstmessage = (): string => 'Приветствие';
export const assistants_form_firstmessagedesc = (): string => 'Настройте приветственное сообщение.';
export const assistants_form_firstmessageplaceholder = (): string => 'Здравствуйте! Чем могу помочь?';
export const assistants_form_firstmessagerequired = (): string =>
	'Введите приветственное сообщение или отключите приветствие.';
export const assistants_form_forwardnumber = (): string => 'Номер для переадресации';
export const assistants_form_forwardnumberrequired = (): string => 'Укажите корректный номер для переадресации.';
export const assistants_form_forwardnumberhelp = (): string =>
	'Номер телефона, на который будут переводиться звонки, когда ассистенту нужно соединить звонящего с человеком.';
export const assistants_form_integrationsdesc = (): string =>
	'Выберите интеграции, к которым ассистент может обращаться во время звонка.';
export const assistants_form_integrationsmanage = (): string => 'Управлять интеграциями';
export const assistants_form_integrationsnone = (): string => 'Интеграции пока не подключены.';
export const assistants_form_integrationsrecommended = (): string => 'Рекомендуется';
export const assistants_form_integrationsuseall = (): string => 'Использовать все активные интеграции';
export const assistants_form_mcpserversdesc = (): string =>
	'Выберите MCP-серверы, инструменты которых доступны ассистенту во время звонка.';
export const assistants_form_mcpserversmanage = (): string => 'Управлять MCP-серверами';
export const assistants_form_mcpserversnone = (): string => 'MCP-серверы пока не подключены.';
export const assistants_form_mcpserverstitle = (): string => 'MCP-серверы';
export const assistants_form_mcpserversuseall = (): string => 'Использовать все доступные MCP-серверы';
export const assistants_form_message = (): string => 'Сообщение';
export const assistants_form_name = (): string => 'Имя';
export const assistants_form_nameplaceholder = (): string => 'например, Алекс из поддержки';
export const assistants_form_namerequired = (): string => 'Введите имя ассистента';
export const assistants_form_recording = (): string => 'Запись разговора';
export const assistants_form_recordingconsentmessage = (): string => 'Сообщение о согласии';
export const assistants_form_recordingconsentmessageplaceholder = (): string =>
	'Этот звонок может быть записан в целях контроля качества.';
export const assistants_form_recordingdesc = (): string => 'Настройка записи разговоров и уведомления о записи.';
export const assistants_form_selfimprove = (): string => 'Самообучение';
export const assistants_form_selfimprovedesc = (): string =>
	'Ассистент учится на каждом звонке и автоматически улучшает своё поведение.';
export const assistants_form_selfimproveenabled = (): string => 'Включить самообучение';
export const assistants_form_sendfirstmessage = (): string => 'Начать звонок с приветствия';
export const assistants_form_systemprompt = (): string => 'Инструкции';
export const assistants_form_systempromptdesc = (): string => 'Как ваш ассистент должен себя вести.';
export const assistants_form_systempromptplaceholder = (): string =>
	'Вы — дружелюбный ассистент службы поддержки клиентов...';
export const assistants_form_transcriptemailduplicate = (): string => 'Этот адрес уже добавлен';
export const assistants_form_transcriptemailhelp = (): string => 'Можно указать нескольких получателей.';
export const assistants_form_transcriptemailinvalid = (): string => 'Введите корректный адрес электронной почты';
export const assistants_form_transcriptemailplaceholder = (): string => 'email@example.com';
export const assistants_form_transcriptemails = (): string => 'Отправка результатов звонка';
export const assistants_form_transcriptemailsdesc = (): string =>
	'Отправлять расшифровки и резюме звонков этим получателям по почте после каждого звонка.';
export const assistants_form_transferenable = (): string => 'Разрешить перевод звонка';
export const assistants_form_transfertool = (): string => 'Перевод звонка';
export const assistants_form_transfertooldesc = (): string => 'Разрешить ассистенту переводить звонок на человека.';
export const assistants_form_voice = (): string => 'Голос';
export const assistants_form_voicedesc = (): string => 'Как ваш ассистент звучит.';
export const assistants_voicestudio_caption = (): string => 'Ассистент произнесёт:';
export const assistants_voicestudio_error = (): string => 'Не получилось воспроизвести голос. Попробуйте снова.';
export const assistants_voicestudio_feminine = (): string => 'Женские';
export const assistants_voicestudio_masculine = (): string => 'Мужские';
export const assistants_voicestudio_persona = (): string => 'Амплуа';
export const assistants_voicestudio_phraselabel = (): string => 'Что скажет ассистент';
export const assistants_voicestudio_phraseplaceholder = (): string => 'Например: Здравствуйте! Чем могу помочь?';
export const assistants_voicestudio_play = (p: { name: string }): string => `Прослушать голос ${p.name}`;
export const assistants_knowledge_description = (): string =>
	'Выберите файлы, которые ассистент сможет использовать во время звонков.';
export const assistants_knowledge_manage = (): string => 'Управлять знаниями';
export const assistants_knowledge_title = (): string => 'Знания';
export const assistants_leaderboard_busiest = (): string => 'Самый активный';
export const assistants_leaderboard_fastestresolver = (): string => 'Самый быстрый';
export const assistants_leaderboard_mostcosteffective = (): string => 'Самый экономичный';
export const assistants_leaderboard_allgood = (): string => 'Все в порядке';
export const assistants_leaderboard_needsattention = (): string => 'Требует внимания';
export const assistants_leaderboard_nodata = (): string => 'Недостаточно данных';
export const assistants_leaderboard_topperformer = (): string => 'Самый эффективный';
export const assistants_new_title = (): string => 'Новый ассистент';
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
	'Квалификация клиентов, BANT-опрос, структурированная карточка';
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
export const assistants_subtitle = (): string => 'Кто отвечает на звонки и как себя ведёт.';
export const assistants_table_actions = (): string => 'Действия';
export const assistants_table_calls = (): string => 'Звонки';
export const assistants_table_cost = (): string => 'Расходы';
export const assistants_table_created = (): string => 'Нанят';
export const assistants_table_name = (): string => 'Имя';
export const assistants_table_voice = (): string => 'Голос';
export const assistants_tabs_analytics = (): string => 'Аттестация';
export const assistants_tabs_configuration = (): string => 'Профиль';
export const assistants_tabs_learning = (): string => 'Обучение';
export const assistants_test = (): string => 'Тестировать';
export const assistants_testcallstarted = (): string => 'Тестовый звонок запущен! Ваш телефон скоро зазвонит.';
export const assistants_testpanel_description = (): string => 'Позвоните или поговорите голосом.';
export const assistants_testpanel_phone = (): string => 'Телефон';
export const assistants_testpanel_title = (): string => 'Протестируйте ассистента';
export const teams_testpanel_title = (): string => 'Протестируйте команду';
export const teams_testpanel_description = (): string =>
	'Позвоните или поговорите голосом — и проверьте, как специалисты передают разговор.';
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
export const billing_balance_burn_label = (): string => 'Списание за активные номера';
export const billing_balance_burn_value = (p: { amount: string | number }): string => `${p.amount}/мес`;
export const billing_balance_description = (): string =>
	'Общий баланс для минут сверх включённых, аренды номеров, смены тарифа и продления подписки.';
export const billing_balance_empty_with_burn = (): string => 'Баланс пуст — пополните, иначе номера приостановятся.';
export const billing_balance_runway_days = (p: { days: number }): string =>
	plural(p.days, {
		one: `Примерно ${p.days} день аренды номеров`,
		few: `Примерно ${p.days} дня аренды номеров`,
		many: `Примерно ${p.days} дней аренды номеров`,
		other: `Примерно ${p.days} дня аренды номеров`
	});
export const billing_balance_runway_scope = (): string =>
	'Оценка только для аренды номеров. Звонки и продление подписки тоже расходуют этот баланс и сократят срок.';
export const billing_balance_title = (): string => 'Баланс';
export const billing_balance_topup = (): string => 'Пополнить';
export const billing_banner_balance_low_body = (): string => 'Пополните, чтобы не прерывать звонки.';
export const billing_banner_balance_low_heading = (): string => 'Баланс заканчивается';
export const billing_banner_bundle_exhausted_body = (): string => 'Пополните баланс, чтобы продолжить звонки.';
export const billing_banner_bundle_exhausted_heading = (): string => 'Включённые минуты закончились';
export const billing_blocked_bundle_exhausted = (): string => 'Пакет минут исчерпан — пополните баланс';
export const billing_blocked_cancelled = (): string => 'Подписка отменена';
export const billing_blocked_no_plan = (): string => 'Тариф недоступен — обратитесь в поддержку';
export const billing_blocked_no_subscription = (): string => 'Нет активной подписки';
export const billing_blocked_payment_pending = (): string => 'Проверяем статус оплаты — списаний за звонки нет';
export const billing_blocked_suspended = (): string => 'Доступ приостановлен за неуплату — оплатите подписку';
export const billing_blocked_spend_cap = (): string => 'Достигнут лимит расходов за месяц';
export const billing_blocked_trial_exhausted = (): string => 'Пробные минуты закончились';
export const billing_blocked_trial_unavailable = (): string => 'Пробный период недоступен';
export const billing_blocked_unpaid = (): string => 'Подписка не продлена — звонки остановлены';
export const billing_banner_blocked_body = (): string => 'Звонки недоступны. Обратитесь в поддержку, если это ошибка.';
export const billing_banner_payment_pending_heading = (): string => 'Проверяем статус оплаты';
export const billing_banner_payment_pending_body = (): string =>
	'Звонки временно приостановлены без списаний. Мы сверяем платёж с банком.';
export const billing_banner_cancelled_body = (): string =>
	'Звонки и аренда номеров недоступны. Оформите тариф, чтобы продолжить.';
export const billing_banner_cancelled_heading = (): string => 'Подписка отменена';
export const billing_banner_cta_adjust_cap = (): string => 'Изменить лимит';
export const billing_banner_cta_topup = (): string => 'Пополнить';
export const billing_return_check_status = (): string =>
	'Вы вернулись со страницы оплаты. Результат указан в истории операций. Если подтверждение ещё не пришло, проверьте статус — не платите повторно.';
export const billing_next_retry = (p: { date: string }): string => `Следующая попытка продления: ${p.date}`;
export const billing_banner_past_due_terminates = (p: { date: string }): string =>
	`Новые звонки остановлены, номера приостановлены. Оплатите подписку до ${p.date} — иначе она будет завершена, а номера отключены.`;
export const billing_banner_past_due_body = (): string =>
	'Новые звонки остановлены. Оплатите подписку, чтобы продолжить.';
export const billing_banner_grace_body = (): string =>
	'Оплата за новый период ещё не поступила. Звонки пока работают — завершите оплату, чтобы они не остановились.';
export const billing_banner_past_due_heading = (): string => 'Подписка не продлена';
export const billing_banner_spend_cap_body = (): string =>
	'Звонки приостановлены: месячный лимит расходов исчерпан. Увеличьте лимит или дождитесь его обновления.';
export const billing_banner_spend_cap_until = (p: { date: string }): string =>
	`Звонки приостановлены: лимит расходов исчерпан. Он обновится ${p.date} — чтобы продолжить раньше, увеличьте лимит.`;
export const billing_banner_spend_cap_heading = (): string => 'Достигнут лимит расходов';
export const billing_spend_cap_amount = (): string => 'Лимит в месяц';
export const billing_spend_cap_description = (): string =>
	'Останавливать новые звонки, когда расходы за месяц (звонки и аренда номеров) достигнут лимита.';
export const billing_spend_cap_invalid = (): string => 'Укажите сумму больше нуля с точностью до копеек.';
export const billing_spend_cap_save = (): string => 'Сохранить';
export const billing_spend_cap_title = (): string => 'Лимит расходов';
export const billing_status_active = (): string => 'Активен';
export const billing_status_cancelled = (): string => 'Отменён';
export const billing_status_failed = (): string => 'Не удалось';
export const billing_status_past_due = (): string => 'Просрочен';
export const billing_status_pending = (): string => 'В обработке';
export const billing_status_succeeded = (): string => 'Успешно';
export const billing_status_trialing = (): string => 'Пробный период';
export const billing_topup_cancel = (): string => 'Отмена';
export const billing_topup_custom = (): string => 'Другая сумма';
export const billing_topup_description = (): string =>
	'Деньги зачисляются на баланс сразу после оплаты. Это разовое списание — без автоплатежей.';
export const billing_topup_min_amount = (p: { amount: string }): string =>
	`Укажите сумму от ${p.amount} с точностью до копеек.`;
export const billing_topup_no_redirect = (): string =>
	'Не удалось открыть страницу оплаты. Прежде чем пробовать снова, проверьте историю платежей.';
export const billing_topup_submit = (): string => 'Оплатить';
export const billing_topup_title = (): string => 'Пополнить баланс';
export const billing_usage_cycle_ends_on = (p: { date: string }): string => `Минуты обновятся ${p.date}`;
export const billing_topup_method_card = (): string => 'Картой';
export const billing_topup_method_sbp = (): string => 'СБП';
export const billing_topup_method_invoice = (): string => 'По счёту';
export const billing_topup_get_invoice = (): string => 'Выставить счёт';
export const billing_topup_invoice_issued = (p: { number: string }): string => `Счёт № ${p.number} выставлен`;
export const billing_topup_invoice_hint = (): string =>
	'Оплатите счёт с расчётного счёта организации — баланс пополнится автоматически после поступления средств.';
export const billing_topup_invoice_pdf = (): string => 'Скачать счёт (PDF)';
export const billing_topup_sbp_qr_instructions = (): string =>
	'Отсканируйте QR-код приложением вашего банка для бизнеса (Т-Бизнес, СберБизнес, ВТБ Бизнес и др.) и подтвердите платёж. Баланс пополнится сразу после поступления средств.';
export const billing_topup_sbp_description = (): string =>
	'Для юрлиц: отсканируйте QR-код из приложения банка вашей организации — деньги придут моментально.';
export const billing_topup_invoice_description = (): string =>
	'Выставим счёт на вашу организацию — потребуются заполненные реквизиты юр. лица.';
export const billing_renewal_split = (p: { balance: string; card: string }): string =>
	`Спишется ${p.balance} с баланса + ${p.card} картой`;
export const billing_renewal_from_balance = (): string => 'Продление спишется с баланса';
export const billing_renewal_from_card = (): string => 'Продление спишется с карты';
export const billing_renewal_no_autopay = (p: { amount: string; date: string }): string =>
	`Карта не привязана — продление спишется с баланса. Пополните его ещё на ${p.amount} до ${p.date}, чтобы звонки не остановились.`;
export const billing_renewal_by_invoice = (p: { date: string; days: number }): string =>
	plural(p.days, {
		one: `Счёт на продление придёт на почту накануне ${p.date}. На оплату — ${p.days} календарный день.`,
		few: `Счёт на продление придёт на почту накануне ${p.date}. На оплату — ${p.days} календарных дня.`,
		many: `Счёт на продление придёт на почту накануне ${p.date}. На оплату — ${p.days} календарных дней.`,
		other: `Счёт на продление придёт на почту накануне ${p.date}. На оплату — ${p.days} календарных дня.`
	});
export const calls_calldetails = (): string => 'О звонке';
export const calls_choose_workspace = (): string => 'Выбрать рабочее пространство';
export const calls_calling = (): string => 'Вызов...';
export const calls_details_aiassistant = (): string => 'ИИ-ассистент';
export const calls_details_assistantconfig = (): string => 'Ассистент';
export const calls_details_assistantconfigdescription = (): string => 'Профиль ассистента на момент звонка.';
export const calls_details_atcalltime = (): string => '(профиль на момент звонка)';
export const calls_details_called = (): string => 'Вызываемый';
export const calls_details_callended = (): string => 'Звонок завершён';
export const calls_details_caller = (): string => 'Звонящий';
export const calls_details_callfaileddescription = (): string => 'Звонок завершился с ошибкой, сообщения не записаны.';
export const calls_details_callid = (): string => '№ звонка';
export const calls_details_callinformation = (): string => 'Расшифровка, запись и детали звонка.';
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
export const calls_details_downloadtranscript = (): string => 'Скачать расшифровку';
export const calls_details_duration = (): string => 'Длительность';
export const calls_details_ended = (): string => 'Завершён';
export const calls_details_endreason = (): string => 'Причина завершения';
export const calls_details_entry = (): string => 'Принял звонок';
export const calls_details_handoff = (): string => 'Передан специалисту';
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
export const calls_details_participants = (): string => 'Участники разговора';
export const calls_details_recording = (): string => 'Запись';
export const calls_details_recordingdisabled = (): string => 'Была отключена для этого ассистента на момент звонка.';
export const calls_details_recordingmissing = (): string => 'Аудио не сохранилось, но расшифровка доступна полностью.';
export const calls_details_recordingenable = (): string => 'Включить запись';
export const calls_details_scheduled = (): string => 'Запланирован';
export const calls_details_sentimentscoretooltip = (): string =>
	'Оценка от -1 (очень негативная) до +1 (очень позитивная)';
export const calls_details_started = (): string => 'Начат';
export const calls_details_stoplistening = (): string => 'Остановить прослушивание';
export const calls_details_summary = (): string => 'Резюме';
export const calls_details_timeline = (): string => 'Хронология';
export const calls_details_transcript = (): string => 'Расшифровка звонка';
export const calls_details_viewcurrentconfig = (): string => 'Текущий профиль';
export const calls_direction_incoming = (): string => 'Входящий';
export const calls_match_summary = (): string => 'В резюме';
export const calls_match_transcript = (): string => 'В разговоре';
export const calls_search_noresults = (p: { query: string }): string =>
	`По запросу «${p.query}» ничего не найдено. Измените запрос или сбросьте фильтры.`;
export const calls_direction_incomingcall = (): string => 'Входящий звонок';
export const calls_direction_outgoing = (): string => 'Исходящий';
export const calls_direction_outgoingcall = (): string => 'Исходящий звонок';
export const calls_endreason_assistant_hangup = (): string => 'Ассистент завершил';
export const calls_endreason_assistant_request = (): string => 'Ассистент завершил звонок';
export const calls_endreason_error = (): string => 'Ошибка';
export const calls_endreason_heartbeat_timeout = (): string => 'Потеря соединения';
export const calls_endreason_max_duration_reached = (): string => 'Достигнута макс. длительность';
export const calls_endreason_media_lost = (): string => 'Обрыв связи';
export const calls_endreason_silence_timeout = (): string => 'Завершён по тишине';
export const calls_endreason_unknown = (): string => 'Неизвестно';
export const calls_endreason_user_hangup = (): string => 'Собеседник завершил';
export const calls_endreason_no_answer = (): string => 'Нет ответа';
export const calls_endreason_busy = (): string => 'Занято';
export const calls_exportcsv = (): string => 'Экспорт CSV';
export const calls_filters_all = (): string => 'Все';
export const calls_filters_completed = (): string => 'Завершённые';
export const calls_filters_searchplaceholder = (): string => 'Поиск среди звонков...';
export const calls_form_phonenumber = (): string => 'Номер телефона';
export const calls_form_phonenumberhelp = (): string => 'Введите номер телефона для звонка.';
export const calls_form_phonenumberinvalid = (): string =>
	'Введите корректный номер телефона в формате E.164 (например, +7 999 123-45-67)';
export const calls_form_destinationcountry = (): string => 'Звонки доступны только на номера с кодами +7 и +375';
export const calls_form_destinationpremium = (): string => 'Звонки на премиум-номера не поддерживаются';
export const calls_form_selectassistant = (): string => 'Выберите ассистента';
export const calls_newcall = (): string => 'Позвонить';
export const calls_nocalls = (): string => 'Звонков пока нет';
export const calls_nocallsdescription = (): string =>
	'Совершите звонок, чтобы увидеть его здесь. Вы получите расшифровку, длительность и другую информацию.';
export const calls_sentiment_negative = (): string => 'Негативное';
export const calls_sentiment_neutral = (): string => 'Нейтральное';
export const calls_sentiment_positive = (): string => 'Позитивное';
export const calls_sortby = (): string => 'Сортировка';
export const calls_sort_relevance = (): string => 'По релевантности';
export const calls_startcall = (): string => 'Позвонить';
export const calls_status_cancelled = (): string => 'Отменён';
export const calls_status_completed = (): string => 'Завершён';
export const calls_status_error = (): string => 'Ошибка';
export const calls_status_processing = (): string => 'Обработка';
export const calls_status_queued = (): string => 'В очереди';
export const calls_status_rejected = (): string => 'Отклонён';
export const calls_status_scheduled = (): string => 'Запланирован';
export const calls_stats_avgpercall = (): string => 'Среднее за звонок';
export const calls_subtitle = (): string => 'История звонков с записями и расшифровками.';
export const calls_table_assistant = (): string => 'Ассистент';
export const calls_table_created = (): string => 'Создан';
export const calls_table_direction = (): string => 'Направление';
export const calls_table_duration = (): string => 'Длительность';
export const calls_table_number = (): string => 'Номер';
export const calls_table_sentiment = (): string => 'Настроение';
export const calls_table_status = (): string => 'Статус';
export const calls_title = (): string => 'Звонки';
export const calls_call_title = (): string => 'Звонок';
export const campaigns_actions_pause = (): string => 'Пауза';
export const campaigns_actions_start = (): string => 'Запустить';
export const campaigns_actions_stop = (): string => 'Остановить';
export const campaigns_clone = (): string => 'Дублировать';
export const campaigns_attest_title = (): string => 'Подтвердите базу для обзвона';
export const campaigns_attest_description = (): string =>
	'Мы звоним по вашему поручению — согласие у клиентов получаете вы.';
export const campaigns_attest_checkbox = (): string =>
	'Это мои клиенты, и согласие на обработку их данных у меня есть.';
export const campaigns_attest_purpose_label = (): string => 'Цель звонков';
export const campaigns_attest_purpose_informing = (): string => 'Информирование';
export const campaigns_attest_purpose_service = (): string => 'Клиентский отдел';
export const campaigns_attest_purpose_hint_informing = (): string => 'Подтверждения, напоминания, статусы заказов.';
export const campaigns_attest_purpose_hint_service = (): string => 'Ответы на обращения и работа с клиентской базой.';
export const campaigns_attest_confirm = (): string => 'Подтвердить и запустить';
export const campaigns_attest_error = (): string => 'Не удалось сохранить подтверждение';
export const campaigns_attest_rerun_note = (): string =>
	'Обзвон начнётся заново по тем же контактам, прошлые звонки сохранятся.';
export const campaigns_confirmcancel = (): string => 'Это действие нельзя отменить.';
export const campaigns_confirmcancel_title = (): string => 'Остановить кампанию?';
export const campaigns_confirmdelete = (): string => 'Удалить эту кампанию?';
export const campaigns_createcampaign = (): string => 'Создать кампанию';
export const campaigns_editcampaign = (): string => 'Измените расписание, контакты и ассистента.';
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
export const campaigns_form_csvmalformed = (): string => 'Не удалось разобрать CSV — проверьте формат файла';
export const campaigns_form_csvformatexample = (): string =>
	'Формат: +7 999 123-45-67,Иван Иванов (по одному на строку)';
export const campaigns_form_csvformathelp = (): string => 'Загрузите CSV-файл с номерами телефонов и именами.';
export const campaigns_form_csvinvalidformat = (): string => 'Некорректный формат файла. Загрузите файл .csv или .txt';
export const campaigns_form_csvinvalidphone = (p: { line: string | number; phone: string | number }): string =>
	`Некорректный номер телефона в строке ${p.line}: ${p.phone}`;
export const campaigns_form_csvblockeddestination = (p: { line: string | number; phone: string | number }): string =>
	`Строка ${p.line}: номер ${p.phone} недоступен для обзвона (только +7 и +375, без премиум-номеров)`;
export const campaigns_form_csvnocontacts = (): string => 'В CSV не найдено корректных контактов';
export const campaigns_form_csvtoomanycontacts = (p: { max: string | number }): string =>
	`В файле больше ${p.max} контактов — разделите обзвон на несколько кампаний`;
export const campaigns_form_csvreaderror = (): string => 'Не удалось прочитать CSV-файл';
export const campaigns_form_csvuploadsuccess = (p: { count: string | number }): string =>
	`Загружено контактов: ${p.count}`;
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
export const campaigns_new_title = (): string => 'Новая кампания';
export const campaigns_newcampaign = (): string => 'Создать кампанию';
export const campaigns_nocampaigns = (): string => 'Кампаний пока нет';
export const campaigns_nocampaignsdescription = (): string =>
	'Создайте первую кампанию, чтобы связаться сразу с несколькими контактами.';
export const campaigns_removecontacts = (): string => 'Удалить контакты';
export const campaigns_rerun = (): string => 'Перезапустить';
export const campaigns_stats_completed = (): string => 'Завершено';
export const campaigns_stats_failed = (): string => 'Неуспешно';
export const campaigns_stats_totalcontacts = (): string => 'Контакты';
export const campaigns_status_completed = (): string => 'Завершена';
export const campaigns_status_draft = (): string => 'Черновик';
export const campaigns_status_paused = (): string => 'Приостановлена';
export const campaigns_status_running = (): string => 'Выполняется';
export const campaigns_status_scheduled = (): string => 'Запланирована';
export const campaigns_status_stopped = (): string => 'Остановлена';
export const campaigns_subtitle = (): string => 'Обзвон списка контактов по расписанию.';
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
export const campaigns_table_status = (): string => 'Статус';
export const campaigns_tabs_overview = (): string => 'Обзор';
export const campaigns_title = (): string => 'Кампании';
export const campaigns_viewcampaign = (): string => 'Ход и результаты обзвона.';
export const commandpalette_actions_newassistant = (): string => 'Нанять нового ассистента';
export const commandpalette_actions_newcampaign = (): string => 'Создать кампанию';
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
export const csv_callednumber = (): string => 'Вызываемый номер';
export const csv_cost = (): string => 'Стоимость';
export const csv_date = (): string => 'Дата';
export const csv_direction = (): string => 'Направление';
export const csv_duration = (): string => 'Длительность (с)';
export const csv_outgoingnumber = (): string => 'Исходящий номер';
export const csv_sentiment = (): string => 'Настроение';
export const csv_status = (): string => 'Статус';
export const dashboard_alltime = (): string => 'За всё время';
export const dashboard_avgpercall = (p: { value: string | number }): string => `В среднем ${p.value}`;
export const dashboard_callactivity = (): string => 'Активность звонков';
export const dashboard_callactivitydesc = (): string => 'Динамика количества звонков.';
export const dashboard_chartbar_aria = (p: { count: number; date: string }): string =>
	`${common_calls_count({ count: p.count })} ${p.date}`;
export const dashboard_completed = (): string => 'Завершено';
export const dashboard_completed_count = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} завершён`,
		few: `${p.count} завершено`,
		many: `${p.count} завершено`,
		other: `${p.count} завершено`
	});
export const dashboard_createfirstassistant = (): string => 'Создайте первого ассистента';
export const dashboard_error = (): string => 'Ошибка';
export const dashboard_chart_other = (): string => 'Прочие';
export const dashboard_error_count = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} ошибка`,
		few: `${p.count} ошибки`,
		many: `${p.count} ошибок`,
		other: `${p.count} ошибок`
	});
export const dashboard_activephones = (): string => 'Активные номера';
export const dashboard_makefirstcall = (): string => 'Совершите первый звонок';
export const dashboard_manageassistants = (): string => 'Управление ассистентами';
export const dashboard_managephones = (): string => 'Управление номерами';
export const dashboard_nocalldata = (): string => 'Нет данных о звонках';
export const dashboard_nocallsdescription = (): string =>
	'Создайте первого ассистента, чтобы начать обрабатывать звонки.';
export const dashboard_nocallsinperiod = (): string => 'Нет звонков за этот период';
export const dashboard_nocallsyet = (): string => 'Звонков пока нет';
export const dashboard_nosentimentdata = (): string => 'Нет данных о настроении';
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
		one: `Проанализирован ${p.count} звонок`,
		few: `Проанализировано ${p.count} звонка`,
		many: `Проанализировано ${p.count} звонков`,
		other: `Проанализировано ${p.count} звонков`
	});
export const dashboard_sentimentbreakdown = (): string => 'Анализ настроения';
export const dashboard_sentimentdesc = (): string => 'Настроение разговоров.';
export const dashboard_sentimentnegative = (): string => 'Негативное';
export const dashboard_sentimentneutral = (): string => 'Нейтральное';
export const dashboard_sentimentpositive = (): string => 'Позитивное';
export const dashboard_greeting_morning = (): string => 'Доброе утро';
export const dashboard_greeting_day = (): string => 'Добрый день';
export const dashboard_greeting_evening = (): string => 'Добрый вечер';
export const dashboard_greeting_named = (p: { greeting: string; name: string }): string =>
	`${p.greeting}, ${p.name} 👋`;
export const dashboard_greeting_plain = (p: { greeting: string }): string => `${p.greeting} 👋`;
export const dashboard_greeting_latenight_named = (p: { name: string }): string => `Работаете допоздна, ${p.name}? 👋`;
export const dashboard_greeting_latenight_plain = (): string => 'Работаете допоздна? 👋';
export const dashboard_greeting_firstcall_named = (p: { name: string }): string =>
	`${p.name}, ваш первый звонок принят! 🎉`;
export const dashboard_greeting_firstcall_plain = (): string => 'Ваш первый звонок принят! 🎉';
export const dashboard_greeting_newuser_named = (p: { name: string }): string => `Добро пожаловать, ${p.name}! 👋`;
export const dashboard_greeting_newuser_plain = (): string => 'Добро пожаловать! 👋';
export const dashboard_greeting_returning_named = (p: { name: string }): string => `С возвращением, ${p.name} 👋`;
export const dashboard_greeting_returning_plain = (): string => 'С возвращением 👋';
export const dashboard_summary_active = (p: { calls: string; duration: string }): string =>
	`Ваши ассистенты приняли ${p.calls} и провели ${p.duration} на телефоне вместо вас.`;
export const dashboard_summary_empty = (): string => 'Ассистенты на связи и готовы принимать звонки.';
export const dashboard_summary_newuser = (): string =>
	'Создайте первого ИИ-ассистента — и ни один звонок не останется без ответа.';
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
export const dashboard_runway_title_minutes = (): string => 'Минуты';
export const dashboard_runway_title_trial = (): string => 'Пробные минуты';
export const dashboard_runway_title_balance = (): string => 'Баланс';
export const dashboard_runway_minutes_value = (p: { minutes: string }): string => `${p.minutes} мин`;
export const dashboard_runway_ok = (): string => 'Можно звонить';
export const dashboard_runway_low = (): string => 'Минуты заканчиваются';
export const dashboard_runway_on_balance = (): string => 'Звонки оплачиваются с баланса';
export const dashboard_runway_balance_low = (): string => 'Баланс заканчивается — звонки скоро остановятся';
export const dashboard_runway_rental_at_risk = (): string => 'Баланса не хватит на аренду номеров';
export const dashboard_runway_blocked = (): string => 'Звонки остановлены — пополните баланс';
export const dashboard_runway_past_due_balance = (): string => 'Подписка не продлена — звонки идут с баланса';
export const dashboard_runway_past_due_minutes = (): string => 'Продление ожидает оплаты — пакет минут пока доступен';
export const dashboard_runway_bar_a11y = (p: { remaining: string; included: string }): string =>
	`Осталось ${p.remaining} из ${p.included} минут`;
export const dashboard_runway_topup_cta = (): string => 'Пополнить баланс';
export const dashboard_title = (): string => 'Сводка';
export const dashboard_basetitle = (): string => 'Личный кабинет';
export const dashboard_totalassistants = (): string => 'Ассистенты';
export const dashboard_totalcalls = (): string => 'Всего звонков';
export const dashboard_totalcost = (): string => 'Общая стоимость';
export const dashboard_totalduration = (): string => 'Общая длительность';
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
export const integrations_comingsoon = (): string => 'Скоро';
export const integrations_connect = (): string => 'Подключить';
export const integrations_connectbutton = (): string => 'Подключить';
export const integrations_connectviamarketplace = (p: { provider: string | number }): string =>
	`Открыть в маркетплейсе ${p.provider}`;
export const integrations_connecting = (): string => 'Подключение…';
export const integrations_connectmore = (): string => 'Подключить ещё';
export const integrations_connectprovider = (p: { provider: string | number }): string => `Подключить ${p.provider}`;
export const integrations_delete = (): string => 'Отключить';
export const integrations_deleteerror = (): string => 'Не удалось отключить интеграцию';
export const integrations_displayname = (): string => 'Название';
export const integrations_displaynamehelp = (): string => 'Видно только в этом кабинете — выберите узнаваемое имя.';
export const integrations_displaynameplaceholder = (): string => 'Салон — главный филиал';
export const integrations_iiko_description = (): string =>
	'Находите свободные столы и работайте с карточками гостей в iiko.';
export const integrations_iiko_field_api_key = (): string => 'API-ключ';
export const integrations_iiko_field_app_id = (): string => 'ID приложения';
export const integrations_iiko_field_client_secret = (): string => 'Секрет приложения';
export const integrations_iiko_field_organization_id = (): string => 'ID организации';
export const integrations_iiko_name = (): string => 'iiko';
export const integrations_loaderror = (): string => 'Не удалось загрузить интеграции';
export const integrations_opensinnewtab = (): string => 'Откроется в новой вкладке';
export const integrations_retailcrm_description = (): string =>
	'Создавайте заказы и ищите клиентов в retailCRM прямо во время звонка.';
export const integrations_retailcrm_field_api_key = (): string => 'API-ключ';
export const integrations_retailcrm_field_site_code = (): string => 'Код магазина';
export const integrations_retailcrm_field_performer_id = (): string => 'ID ответственного сотрудника';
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
export const integrations_subtitle = (): string => 'Инструменты, которыми ассистент пользуется во время звонка.';
export const integrations_title = (): string => 'Интеграции';
export const integrations_catalog_title = (): string => 'Готовые интеграции';
export const integrations_catalog_desc = (): string => 'Подключите внешние CRM и системы бронирования.';
export const integrations_install_title = (): string => 'Подключение интеграции';
export const integrations_yclients_description = (): string =>
	'Изучайте услуги, ищите свободное время и бронируйте посещение в YCLIENTS.';
export const integrations_yclients_name = (): string => 'YCLIENTS';
export const mcpservers_add = (): string => 'Добавить сервер';
export const mcpservers_confirmdelete = (): string => 'Удалить MCP-сервер?';
export const mcpservers_confirmdeletedesc = (): string =>
	'Ассистенты потеряют доступ к его инструментам. Для повторного подключения понадобится ввести токен заново.';
export const mcpservers_connect = (): string => 'Подключить';
export const mcpservers_connecting = (): string => 'Подключение…';
export const mcpservers_created = (): string => 'MCP-сервер подключён';
export const mcpservers_edittitle = (): string => 'Изменить сервер';
export const mcpservers_updated = (): string => 'MCP-сервер обновлён';
export const mcpservers_tokenkeephint = (): string => 'Оставьте пустым, чтобы не менять сохранённые данные доступа.';
export const mcpservers_delete = (): string => 'Удалить';
export const mcpservers_deleteerror = (): string => 'Не удалось удалить сервер';
export const mcpservers_desc = (): string =>
	'Подключите внешние MCP-серверы — их инструменты станут доступны ассистентам.';
export const mcpservers_displayname = (): string => 'Название';
export const mcpservers_displaynameplaceholder = (): string => 'Мой MCP-сервер';
export const mcpservers_empty = (): string => 'Серверы ещё не подключены';
export const mcpservers_emptydesc = (): string => 'Добавьте MCP-сервер, чтобы открыть ассистентам его инструменты.';
export const mcpservers_error_connect = (): string => 'Не удалось подключиться к MCP-серверу. Проверьте URL и токен.';
export const mcpservers_error_duplicate = (): string => 'Такой MCP-сервер уже подключён.';
export const mcpservers_error_urlnotallowed = (): string => 'Адрес не разрешён. Используйте публичный HTTPS-эндпоинт.';
export const mcpservers_loaderror = (): string => 'Не удалось загрузить MCP-серверы';
export const mcpservers_saveerror = (): string => 'Не удалось подключить сервер';
export const mcpservers_table_name = (): string => 'Название';
export const mcpservers_table_transport = (): string => 'Транспорт';
export const mcpservers_table_url = (): string => 'URL';
export const mcpservers_title = (): string => 'MCP-серверы';
export const mcpservers_token = (): string => 'Токен доступа (Bearer)';
export const mcpservers_tokenhelp = (): string => 'Хранится в зашифрованном виде и больше не отображается.';
export const mcpservers_transport = (): string => 'Транспорт';
export const mcpservers_transport_sse = (): string => 'SSE (устаревший)';
export const mcpservers_transport_streamable_http = (): string => 'Streamable HTTP';
export const mcpservers_url = (): string => 'URL сервера';
export const mcpservers_urlhelp = (): string => 'Только HTTPS — эндпоинт Streamable HTTP или SSE.';
export const mcpservers_urlplaceholder = (): string => 'https://example.com/mcp';
export const knowledge_columndate = (): string => 'Загружен';
export const knowledge_columnname = (): string => 'Название';
export const knowledge_columnsize = (): string => 'Размер';
export const knowledge_columnstatus = (): string => 'Статус';
export const knowledge_deletedocumentconfirm = (): string =>
	'Вы уверены, что хотите удалить этот документ? Это действие нельзя отменить.';
export const knowledge_deletedocumenttitle = (): string => 'Удаление документа';
export const knowledge_description = (): string => 'Документы, по которым ассистенты отвечают клиентам.';
export const knowledge_documentsdescription = (): string => 'Загрузите документы — ассистенты будут отвечать по ним.';
export const knowledge_documentstitle = (): string => 'Документы';
export const knowledge_download = (): string => 'Скачать';
export const knowledge_dropfileshere = (): string => 'Перетащите файлы сюда';
export const knowledge_nodocuments = (): string => 'Документов пока нет';
export const knowledge_nodocumentshint = (): string => 'Дайте вашей ИИ-команде необходимые знания.';
export const knowledge_statusfailed = (): string => 'Ошибка';
export const knowledge_statusprocessing = (): string => 'Обработка';
export const knowledge_statusready = (): string => 'Готов';
export const knowledge_supportedformats = (): string => 'PDF, DOCX, XLSX, TXT и Markdown файлы до 20 МБ';
export const knowledge_title = (): string => 'Знания';
export const knowledge_uploading = (): string => 'Загрузка...';
export const live_callcompleted = (p: { duration: string | number }): string => `Звонок завершён (${p.duration})`;
export const live_callendedwitherror = (p: { error: string | number }): string =>
	`Звонок завершился с ошибкой: ${p.error}`;
export const live_callslist = (): string => 'Активные звонки';
export const live_callslistdesc = (): string => 'Выберите звонок для просмотра расшифровки.';
export const live_connected = (): string => 'Подключено';
export const live_connecting = (): string => 'Подключение...';
export const live_disconnected = (): string => 'Отключено';
export const live_noactivecalls = (): string => 'Нет активных звонков';
export const live_nocallselected = (): string => 'Звонок не выбран';
export const live_nomessages = (): string => 'Сообщений пока нет';
export const live_reconnect = (): string => 'Переподключиться';
export const live_selectcallhint = (): string => 'Выберите звонок из списка для просмотра расшифровки.';
export const live_selectcalltoview = (): string => 'Выберите звонок для просмотра расшифровки.';
export const live_subtitle = (): string => 'Все звонки в реальном времени.';
export const live_title = (): string => 'Мониторинг';
export const live_transcriptiontitle = (): string => 'Расшифровка в реальном времени';
export const live_transcriptionwillappear = (): string => 'Сообщения будут появляться по ходу разговора';
export const live_viewdetails = (): string => 'О звонке';
export const live_waitingforcalls = (): string => 'Звонки появятся здесь после начала.';
export const live_waitingfortranscription = (): string => 'Ожидание расшифровки...';
export const notifications_channel_email_description = (): string => 'Получайте уведомления на адрес вашего аккаунта.';
export const notifications_channel_email_name = (): string => 'Электронная почта';
export const notifications_channel_max_description = (): string =>
	'Получайте уведомления в мессенджере MAX — их пришлёт аллоя.';
export const notifications_channel_max_name = (): string => 'MAX';
export const notifications_channel_telegram_description = (): string =>
	'Получайте уведомления в Telegram — их пришлёт аллоя.';
export const notifications_channel_telegram_name = (): string => 'Telegram';
export const notifications_channel_push_description = (): string =>
	'Получайте уведомления на телефон и компьютер — о новом звонке за секунды, без личных данных внутри.';
export const notifications_channel_push_name = (): string => 'Push-уведомления';
export const settings_push_blocked = (): string =>
	'Уведомления запрещены в настройках браузера. Разрешите их для alloya.ru в настройках сайта и вернитесь сюда.';
export const settings_push_device_on = ({ browser, platform }: { browser: string; platform: string }): string =>
	`${browser} на ${platform}`;
export const settings_push_device_unknown = (): string => 'Устройство';
export const settings_push_disable_here = (): string => 'Отключить на этом устройстве';
export const settings_push_enable = (): string => 'Включить на этом устройстве';
export const settings_push_install = (): string => 'Установить приложение';
export const settings_push_ios_step1 = (): string => 'Нажмите «Поделиться» в Safari';
export const settings_push_ios_step2 = (): string => 'Выберите «На экран «Домой»» и откройте аллоя с экрана';
export const settings_push_ios_title = (): string => 'На iPhone уведомления работают из установленного приложения';
export const settings_push_notconfigured = (): string => 'Push-уведомления пока не настроены на сервере.';
export const settings_push_remove_device = (): string => 'Отключить';
export const settings_push_this_device = (): string => 'это устройство';
export const settings_push_device_lastused = ({ date }: { date: string }): string => `уведомление ${date}`;
export const settings_push_device_added = ({ date }: { date: string }): string => `подключено ${date}`;
export const settings_push_unsupported = (): string => 'Этот браузер не поддерживает push-уведомления.';
export const playground_authexpired = (): string => 'Нужно войти заново';
export const playground_connecting = (): string => 'Соединяем…';
export const playground_connectionerror = (): string => 'Не получилось соединиться';
export const playground_connectionlost = (): string => 'Связь прервалась';
export const playground_handoff = (p: { name: string }): string => `Передано специалисту: ${p.name}`;
export const playground_listening = (): string => 'Слушаю... Говорите в микрофон';
export const playground_micdenied = (): string =>
	'Нет доступа к микрофону. Разрешите доступ в браузере и попробуйте снова.';
export const playground_micerror = (): string =>
	'Не получилось включить микрофон. Проверьте устройство и попробуйте снова.';
export const playground_micnotfound = (): string => 'Микрофон не найден. Подключите микрофон и попробуйте снова.';
export const playground_micretry = (): string => 'Попробовать снова';
export const playground_newsession = (): string => 'Начать заново';
export const playground_reconnect = (): string => 'Продолжить';
export const playground_sessionended = (): string => 'Разговор завершён';
export const playground_startwebcall = (): string => 'Начните разговор с ассистентом';
export const playground_webcall = (): string => 'Браузер';
export const settings_account = (): string => 'Профиль';
export const settings_addphonenumber = (): string => 'Добавить номер';
export const settings_apikeycreateddesc = (): string => 'Скопируйте API-ключ сейчас. Вы больше не сможете его увидеть!';
export const settings_apikeycreatedtitle = (): string => 'API-ключ создан';
export const settings_apikeydeleted = (): string => 'API-ключ удалён';
export const settings_apikeyexpires = (): string => 'Истекает';
export const settings_apikeyexpiry = (): string => 'Срок действия';
export const settings_apikeylastused = (): string => 'Последнее использование';
export const settings_apikeyname = (): string => 'Название';
export const settings_apikeyaccess = (): string => 'Доступ';
export const settings_apikeyaccesshint = (): string =>
	'Права ключа не зависят от того, кто его создал, и сохраняются после ухода сотрудника.';
export const settings_apikeyaccessmember = (): string => 'Совершать звонки и настраивать ассистентов.';
export const settings_apikeyaccessadmin = (): string => 'Дополнительно: номера и участники рабочего пространства.';
export const settings_apikeyaccessmembershort = (): string => 'Звонки и данные';
export const settings_apikeyaccessadminshort = (): string => 'Полный доступ';
export const settings_apikeynameplaceholder = (): string => 'напр., Рабочий ключ';
export const settings_apikeyprefix = (): string => 'Префикс ключа';
export const settings_apikeyrotated = (): string => 'API-ключ обновлён';
export const settings_apikeys = (): string => 'API-ключи';
export const settings_apikeysdesc = (): string =>
	'Управление API-ключами для программного доступа к рабочему пространству.';
export const settings_apikeystitle = (): string => 'API-ключи';
export const settings_billing = (): string => 'Оплата';
export const settings_cancel_confirm_action = (): string => 'Подтвердить отмену';
export const settings_cancel_option_period_end_desc = (p: { date: string | number }): string =>
	`Автопродление отключится. До ${p.date} сохраняются условия тарифа, включённые минуты и лимит расходов.`;
export const settings_cancel_option_period_end_desc_nodate = (): string =>
	'Новых продлений не будет. Оплаченные суммы не возвращаются автоматически — возврат можно запросить по условиям оферты.';
export const settings_cancelatperiodend = (): string => 'Отмена в конце расчётного периода';
export const settings_cancelsubscription = (): string => 'Отменить подписку';
export const settings_cancelsubscription_success = (): string => 'Подписка отменена';
export const settings_changeplan = (): string => 'Сменить тариф';
export const settings_changeplan_confirm_description = (): string => 'Проверьте новый тариф перед подтверждением.';
export const settings_changeplan_confirm_title = (): string => 'Подтвердить смену тарифа';
export const settings_changeplan_current = (): string => 'Текущий';
export const settings_changeplan_current_label = (): string => 'Сейчас';
export const settings_changeplan_description = (): string =>
	'Выберите новый тариф. Повышение действует сразу, понижение — с начала следующего периода.';
export const settings_changeplan_narrative_trial = (): string =>
	'После подтверждения вы перейдёте на страницу оплаты. Тариф активируется сразу после списания.';
export const settings_changeplan_narrative_lapsed = (): string =>
	'После подтверждения откроется страница оплаты. Подписка обновится, как только платёж пройдёт.';
export const settings_changeplan_pay = (p: { amount: string }): string => `Оплатить ${p.amount}`;
export const settings_changeplan_quote_credit = (): string => 'Зачёт неиспользованного периода';
export const settings_changeplan_quote_due = (): string => 'Спишется с баланса рабочего пространства';
export const settings_changeplan_quote_service = (): string => 'Стоимость нового тарифа до конца периода';
export const settings_changeplan_preview_failed = (): string => 'Не удалось рассчитать сумму. Выберите тариф ещё раз.';
export const settings_changeplan_preview_loading = (): string => 'Считаем сумму…';
export const settings_changeplan_preview_scheduled = (p: { date: string }): string =>
	`Текущий тариф работает до ${p.date} — вы уже за него заплатили. Новый начнётся сразу после.`;
export const settings_changeplan_preview_shortfall = (p: { amount: string | number }): string =>
	`Недостаточно средств — не хватает ${p.amount}. Пополните баланс и повторите.`;
export const settings_changeplan_new_label = (): string => 'Новый';
export const settings_changeplan_no_redirect = (): string => 'Не удалось перейти к оплате. Попробуйте ещё раз.';
export const settings_changeplan_select = (): string => 'Перейти';
export const settings_changeplan_success = (): string => 'Тариф изменён';
export const settings_changeplan_scheduled_success = (p: { date: string }): string => `Тариф сменится ${p.date}`;
export const settings_changeplan_scheduled_note = (p: { plan: string; price: string; date: string }): string =>
	`С ${p.date} — тариф «${p.plan}», ${p.price}.`;
export const settings_changeplan_prepaid = (): string =>
	'Следующий период уже оплачен. Сменить тариф можно после его начала.';
export const settings_subscription_ends_on = (p: { date: string }): string => `Подписка закончится ${p.date}.`;
export const settings_changeplan_scheduled_plan = (): string => 'Запланирован';
export const settings_changeplan_scheduled_cancel = (): string => 'Оставить текущий тариф';
export const settings_changeplan_scheduled_cancel_success = (): string => 'Смена тарифа отменена';
export const settings_changeplan_title = (): string => 'Сменить тариф';
export const settings_pay_subscription = (): string => 'Оплатить подписку';
export const settings_subscribe_again = (): string => 'Оформить подписку';
export const settings_changeplan_resumes_renewal = (): string =>
	'Смена тарифа возобновит подписку: автопродление снова включится.';
export const settings_cancel_releases_numbers = (): string =>
	'Арендованные номера отключатся вместе с подпиской — вернуть их будет нельзя.';
export const settings_resubscribe_title = (): string => 'Возобновить подписку';
export const settings_resubscribe_description = (): string =>
	'Выберите тариф и оплатите — звонки и аренда номеров возобновятся сразу после списания.';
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
	'Безвозвратное удаление всех звонков, записей, расшифровок и ссылок на кампании.';
export const settings_compliance_eraseerror = (): string => 'Не удалось удалить данные';
export const settings_compliance_eraseresult = (): string => 'Данные удалены';
export const settings_compliance_erasetitle = (): string => 'Удаление данных (152-ФЗ)';
export const settings_compliance_exportbutton = (): string => 'Экспортировать данные';
export const settings_compliance_exportcomplete = (p: { count: string | number }): string =>
	`Экспортировано записей звонков: ${p.count}`;
export const settings_compliance_exportdesc = (): string =>
	'Экспорт всех записей звонков, расшифровок и метаданных в формате JSON.';
export const settings_compliance_exporterror = (): string => 'Не удалось экспортировать данные';
export const settings_compliance_exporttitle = (): string => 'Экспорт данных (152-ФЗ)';
export const settings_compliance_nodatafound = (): string => 'Данные для этого номера телефона не найдены';
export const settings_compliance_phonehelp = (): string => 'Введите номер телефона субъекта данных в формате E.164';
export const settings_compliance_phonelabel = (): string => 'Номер телефона';
export const settings_compliance_recordingsdeleted = (p: { count: string | number }): string =>
	`Удалено записей: ${p.count}`;
export const settings_compliance_recordingsdeferred = (p: { count: string | number }): string =>
	`Записей в очереди на удаление: ${p.count} — хранилище временно недоступно, удалим автоматически`;
export const settings_compliance_search = (): string => 'Поиск';
export const settings_compliance_searcherror = (): string => 'Не удалось выполнить поиск данных';
export const settings_compliance_searchresult = (p: { count: string | number; phone: string | number }): string =>
	`Найдено звонков: ${p.count} для ${p.phone}`;
export const settings_compliance_title = (): string => 'Соответствие 152-ФЗ';
export const settings_confirmcancelsubscription = (): string => 'Вы уверены, что хотите отменить подписку?';
export const settings_confirmdeleteapikey = (): string =>
	'Вы уверены, что хотите удалить этот API-ключ? Это действие нельзя отменить.';
export const settings_confirmnewpassword = (): string => 'Подтвердите новый пароль';
export const settings_confirmremovemember = (p: { email: string | number }): string =>
	`Вы уверены, что хотите удалить ${p.email} из этого рабочего пространства?`;
export const settings_removemember_title = (): string => 'Удалить участника';
export const settings_confirmrotateapikey = (): string =>
	'Вы уверены, что хотите обновить этот API-ключ? Старый ключ перестанет работать немедленно.';
export const settings_createapikey = (): string => 'Создать API-ключ';
export const settings_createinvite = (): string => 'Создать приглашение';
export const settings_createlink = (): string => 'Создать ссылку';
export const settings_consent_marketing_desc = (): string => 'Новости, обновления и предложения.';
export const settings_consent_marketing_title = (): string => 'Email-рассылка';
export const settings_consent_saved = (): string => 'Настройки сохранены';
export const settings_consent_section_desc = (): string => 'Управляйте согласиями и данными вашей учётной записи.';
export const settings_consent_section_title = (): string => 'Конфиденциальность';
export const settings_currentplan = (): string => 'Текущий тариф';
export const settings_currentplandesc = (): string => 'Ваша подписка и платёжные данные.';
export const settings_dangerzone = (): string => 'Опасная зона';
export const settings_dataexport_button = (): string => 'Скачать мои данные';
export const settings_dataexport_desc = (): string => 'Скачайте копию персональных данных вашей учётной записи.';
export const settings_dataexport_success = (): string => 'Данные выгружены';
export const settings_dataexport_title = (): string => 'Ваши данные';
export const settings_day = (): string => 'день';
export const settings_deleteaccount = (): string => 'Удалить профиль';
export const settings_deleteaccountdescription = (): string =>
	'Безвозвратно удалить ваш профиль и все связанные данные.';
export const settings_deleteaccountwarning = (): string =>
	'Это действие необратимо. Введите вашу электронную почту для подтверждения.';
export const settings_deleteapikey_title = (): string => 'Удалить API-ключ';
export const settings_deletephonenumber = (): string => 'Удалить номер телефона';
export const settings_deletephonenumberconfirm = (): string =>
	'Вы уверены, что хотите удалить этот номер телефона? Это действие нельзя отменить.';
export const settings_editphonenumber = (): string => 'Редактировать номер телефона';
export const settings_emailupdated = (): string => 'Электронная почта обновлена';
export const settings_friendlyname = (): string => 'Название';
export const settings_friendlynameplaceholder = (): string => 'напр., Основной номер поддержки';
export const settings_inboundassistant = (): string => 'Входящий ассистент';
export const settings_inboundassistanthint = (): string =>
	'Входящие звонки на этот номер будут обработаны выбранным ассистентом.';
export const settings_includedminutes = (): string => 'Включённые минуты';
export const settings_invitecode = (): string => 'Код';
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
export const settings_inviteteammember = (): string => 'Пригласить участника';
export const settings_inviteuses = (): string => 'Использований';
export const settings_legal_address = (): string => 'Юридический адрес';
export const settings_legal_address_placeholder = (): string => 'ул. Примерная, д. 1, г. Санкт-Петербург, 190000';
export const settings_legal_contact_email = (): string => 'Электронная почта';
export const settings_legal_contact_email_placeholder = (): string => 'billing@company.ru';
export const settings_legal_contact_name = (): string => 'Контактное лицо';
export const settings_legal_contact_name_placeholder = (): string => 'Иванов И. И.';
export const settings_legal_contact_phone = (): string => 'Номер телефона';
export const settings_legal_entity_name = (): string => 'Полное наименование';
export const settings_legal_entity_name_placeholder = (): string => 'ООО «Пример»';
export const settings_legal_form = (): string => 'Организационно-правовая форма';
export const settings_legal_form_ru_llc = (): string => 'ООО';
export const settings_legal_form_ru_ip = (): string => 'ИП';
export const settings_legal_form_ru_jsc = (): string => 'АО / ПАО';
export const settings_legal_form_ru_nonprofit = (): string => 'НКО / АНО / фонд';
export const settings_legal_form_by_llc = (): string => 'ООО';
export const settings_legal_form_by_ip = (): string => 'ИП';
export const settings_legal_form_by_unitary = (): string => 'УП / ЧУП';
export const settings_legal_form_kz_llp = (): string => 'ТОО';
export const settings_legal_form_kz_ip = (): string => 'ИП';
export const settings_legal_form_kz_jsc = (): string => 'АО';
export const settings_legal_form_required = (): string => 'Выберите организационно-правовую форму';
export const settings_legal_inn_hint_ip = (): string => '12 цифр — личный ИНН индивидуального предпринимателя';
export const settings_legal_inn_hint_yul = (): string => '10 цифр — ИНН юридического лица';
export const settings_legal_inn_lookup_in_progress = (): string => 'Заполняем поля автоматически по ИНН…';
export const settings_legal_inn_lookup_success = (): string => 'Реквизиты найдены и заполнены — проверьте и сохраните.';
export const settings_legal_inn_lookup_inactive = (): string =>
	'Компания не действующая по данным ЕГРЮЛ. Уточните ИНН.';
export const settings_legal_invoice_request_failed = (): string => 'Не удалось отправить запрос. Попробуйте ещё раз.';
export const settings_legal_invoice_request_success = (): string =>
	'Запрос отправлен — мы пришлём счёт на указанную почту.';
export const settings_legal_invoice_request_submit = (): string => 'Запросить счёт';
export const settings_select_plan_title = (): string => 'Выберите тариф';
export const settings_legal_invoice_select_plan_description = (): string =>
	'Счёт будет выставлен на месячную подписку. После оплаты подписка активируется автоматически.';
export const settings_legal_invoice_number_label = (): string => 'Номер счёта';
export const settings_legal_invoice_paid_message = (): string =>
	'Счёт оплачен. Текущее состояние подписки показано выше.';
export const settings_legal_invoice_pending_message = (): string =>
	'Счёт выставлен для оплаты с расчётного счёта. Поступления и зачисления на баланс — в истории платежей ниже.';
export const settings_legal_invoice_download_pdf = (): string => 'Скачать PDF-счёт';
export const settings_sbp_dialog_title = (): string => 'Оплата через СБП за секунды';
export const settings_sbp_select_plan_description = (): string =>
	'Оплатите подписку прямо из мобильного приложения вашего банка. Деньги поступят за несколько секунд — подписка активируется автоматически.';
export const settings_sbp_get_qr = (): string => 'Получить QR-код';
export const settings_sbp_qr_alt = (): string => 'QR-код для оплаты через СБП';
export const settings_sbp_qr_id_label = (): string => 'ID операции';
export const settings_sbp_qr_instructions = (): string =>
	'Отсканируйте QR-код приложением вашего банка для бизнеса (Т-Бизнес, СберБизнес, ВТБ Бизнес и др.) и подтвердите платёж. Подписка активируется сразу после поступления средств.';
export const settings_sbp_copy_link = (): string => 'Скопировать ссылку';
export const settings_sbp_request_failed = (): string =>
	'Не удалось создать платёж через СБП. Попробуйте ещё раз или выберите другой способ оплаты.';
export const settings_sbp_button_label = (): string => 'Оплатить через СБП';
export const settings_legal_kpp = (): string => 'КПП';
export const settings_legal_kpp_hint = (): string => '9 цифр — код причины постановки на учёт';
export const settings_legal_ogrn = (): string => 'ОГРН / ОГРНИП';
export const settings_legal_ogrn_hint_ip = (): string => '15 цифр — ОГРНИП индивидуального предпринимателя';
export const settings_legal_ogrn_hint_yul = (): string => '13 цифр — основной государственный регистрационный номер';
export const settings_legal_profile_description = (): string =>
	'Укажите реквизиты вашей компании, мы активируем подписку сразу после поступления средств.';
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
export const settings_legal_status_unknown = (): string => 'Неизвестно';
export const settings_legal_tax_id_label_inn = (): string => 'ИНН';
export const settings_legal_tax_id_label_unp = (): string => 'УНП';
export const settings_legal_tax_id_label_bin = (): string => 'БИН';
export const settings_legal_tax_id_label_iin = (): string => 'ИИН';
export const settings_legal_profile_load_failed = (): string => 'Не удалось загрузить реквизиты. Попробуйте ещё раз.';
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
export const settings_noassistant = (): string => 'Без ассистента — звонки останутся без ответа';
export const settings_noexpiry = (): string => 'Без срока действия';
export const settings_noinvites = (): string => 'Нет активных приглашений';
export const settings_noinvitesdesc = (): string => 'Создайте ссылку-приглашение для добавления участников команды.';
export const settings_nomembers = (): string => 'Участников команды пока нет';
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
	'Выберите, как вы хотите получать персональные уведомления.';
export const settings_notifications_disable = (): string => 'Отключить';
export const settings_notifications_disable_failed = (): string => 'Не удалось отключить канал. Попробуйте ещё раз.';
export const settings_notifications_disabled_toast = (): string => 'Канал отключён';
export const settings_notifications_enroll = (): string => 'Подключить';
export const settings_notifications_enroll_failed = (): string => 'Не удалось начать подключение. Попробуйте ещё раз.';
export const settings_notifications_load_failed = (): string => 'Не удалось загрузить каналы уведомлений.';
export const settings_notifications_open_bot = (): string => 'Открыть чат';
export const settings_notifications_pending_instructions = (p: { kind: string | number }): string =>
	`Откройте ссылку ниже в ${p.kind} и нажмите «Старт» — мы определим подключение автоматически.`;
export const settings_notifications_status_active = (): string => 'Активно';
export const settings_notifications_status_disabled = (): string => 'Не подключено';
export const settings_notifications_status_error = (): string => 'Ошибка';
export const settings_notifications_status_pending = (): string => 'Ждём подтверждения';
export const settings_notifications_title = (): string => 'Личные каналы уведомлений';
export const settings_overagerate = (): string => 'Стоимость дополнительной минуты';
export const settings_passwordupdated = (): string => 'Пароль обновлён';
export const settings_paymentamount = (): string => 'Сумма';
export const settings_paymentdate = (): string => 'Дата';
export const settings_paymenthistory = (): string => 'История операций';
export const settings_paymenthistorydesc = (): string => 'Ваши недавние платежи и счета.';
export const settings_payment_recovery_title = (): string => 'Незавершённый платёж';
export const settings_payment_recovery_help = (): string =>
	'Проверьте предыдущий платёж в истории операций перед новой оплатой.';
export const settings_paymentpurpose = (): string => 'Назначение';
export const settings_paymentpurpose_subscription = (): string => 'Оплата тарифа';
export const settings_paymentpurpose_topup = (): string => 'Пополнение баланса';
export const settings_paymentstatus = (): string => 'Статус';
export const settings_payment_awaiting = (): string => 'Ожидает оплаты';
export const settings_payment_processing = (): string => 'Статус уточняется';
export const settings_payment_authentication = (): string => 'Требуется подтверждение в банке';
export const settings_payment_confirmation = (): string => 'Ожидаем подтверждения';
export const settings_payment_paid = (): string => 'Оплачен';
export const settings_payment_declined = (): string => 'Оплата отклонена';
export const settings_payment_failed = (): string => 'Не завершён';
export const settings_payment_authentication_help = (): string =>
	'Завершите подтверждение в открытом окне банка, затем проверьте статус. Не начинайте новую оплату.';
export const settings_payment_confirmation_help = (): string =>
	'Результат ещё не подтверждён. Не платите повторно. Если статус долго не меняется, обратитесь в поддержку.';
export const settings_payment_declined_help = (): string => 'Проверьте ограничения карты в банке перед новой оплатой.';
export const settings_payment_check = (): string => 'Проверить статус';
export const settings_payment_checking = (): string => 'Проверяем…';
export const settings_payment_checked = (): string => 'Статус проверен';
export const settings_payment_open = (): string => 'Продолжить оплату';
export const settings_payment_invoice = (): string => 'Открыть счёт';
export const settings_perminute = (): string => '/мин';
export const settings_permonth = (): string => '/мес';
export const settings_plan_remaining = (): string => 'Осталось минут';
export const settings_payment_balance_credit = (p: { amount: string }): string => `Зачислено на баланс: ${p.amount}`;
export const settings_payment_requested = (p: { amount: string }): string => `Сумма к оплате: ${p.amount}`;
export const settings_payment_refunded = (p: { amount: string }): string => `Возвращено: ${p.amount}`;
export const settings_payment_reconciliation_title = (): string => 'Проверяем банковский платёж';
export const settings_payment_reconciliation_description = (): string =>
	'Поступление по этому платежу требует ручной сверки. Если есть вопросы, напишите в поддержку.';
export const settings_period_ends_on = (p: { date: string }): string => `Действует до ${p.date}`;
export const settings_resumesubscription = (): string => 'Возобновить подписку';
export const settings_resumesubscription_success = (): string => 'Подписка возобновлена';
export const settings_phonebyoc_advanced = (): string => 'Дополнительно';
export const settings_phonebyoc_authhint = (): string =>
	'Заполните оба поля или оставьте пустыми (для авторизации по IP).';
export const settings_phonebyoc_connect = (): string => 'Подключить SIP-транк';
export const settings_phonebyoc_connecting = (): string => 'Подключение…';
export const settings_phonebyoc_descshort = (): string =>
	'Используйте существующий номер у любого оператора — подключим ваш SIP-транк напрямую, без переноса номера.';
export const settings_phonebyoc_intro = (): string =>
	'Подключите SIP-транк своего оператора (МТС, Билайн, Мегафон, Ростелеком, корпоративная АТС) — звонки на ваш существующий номер будут поступать ассистенту без смены номера.';
export const settings_phonebyoc_lasttested = (p: { value: string | number }): string =>
	`Последняя проверка: ${p.value}`;
export const settings_phonebyoc_never_tested = (): string => 'Проверка не выполнялась';
export const settings_phonebyoc_outboundproxy = (): string => 'Исходящий прокси';
export const settings_phonebyoc_outboundproxyhint = (): string =>
	'Заполните, только если оператор требует отдельный proxy-сервер (редко).';
export const settings_phonebyoc_outboundproxyplaceholder = (): string => 'proxy.example.com:5060';
export const settings_phonebyoc_password = (): string => 'Пароль SIP';
export const settings_phonebyoc_passwordplaceholder = (): string => '••••••••';
export const settings_phonebyoc_phonenumber = (): string => 'Ваш существующий номер';
export const settings_phonebyoc_phonenumberhint = (): string =>
	'Тот же номер, который вы используете в рекламе и на сайте — мы свяжем его с ассистентом через SIP.';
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
	`Проверка настроек не прошла: ${p.reason}`;
export const settings_phonebyoc_testsucceeded = (): string => 'SIP-транк настроен';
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
export const settings_phonerental_category_hint = (): string => 'Чем выше категория, тем красивее и дороже номер.';
export const settings_phonerental_confirm = (p: { amount: string | number }): string => `Подключить за ${p.amount} ₽`;
export const settings_phonerental_confirm_short = (): string => 'Подключить';
export const settings_phonerental_costlabel = (): string => 'Ежемесячная плата';
export const settings_phonerental_costvalue = (p: { monthly: string | number }): string => `${p.monthly} ₽/мес`;
export const settings_phonerental_intro = (): string =>
	'Подключим новый российский номер — он будет отвечать на звонки сразу же. Подходит, если у вас ещё нет номера или вам нужен дополнительный.';
export const settings_phonerental_loading = (): string => 'Загружаем…';
export const settings_phonerental_catalog_unavailable = (): string =>
	'Каталог номеров временно недоступен. Попробуйте ещё раз через минуту — или напишите в поддержку, поможем подключить номер вручную.';
export const settings_phonerental_loading_regions = (): string => 'Загружаем регионы…';
export const settings_phonerental_loading_numbers = (): string => 'Загружаем свободные номера…';
export const settings_phonerental_number = (): string => 'Номер';
export const settings_phonerental_refresh = (): string => 'Обновить список';
export const settings_phonerental_no_numbers = (): string =>
	'В этом регионе сейчас нет свободных номеров. Выберите другой регион.';
export const settings_phonerental_region = (): string => 'Регион';
export const settings_phonerental_region_placeholder = (): string => 'Выберите регион';
export const settings_phonerental_region_search = (): string => 'Поиск по названию…';
export const settings_phonerental_region_empty = (): string => 'Регион не найден';
export const settings_phonerental_tier_regular = (): string => 'Обычный';
export const settings_phonerental_tier_bronze = (): string => 'Бронзовый';
export const settings_phonerental_tier_silver = (): string => 'Серебряный';
export const settings_phonerental_tier_gold = (): string => 'Золотой';
export const settings_phonerental_tier_platinum = (): string => 'Платиновый';
export const settings_phonerental_tier_exclusive = (): string => 'Эксклюзивный';
export const settings_phonerental_renting = (): string => 'Подключаем номер…';
export const settings_phonerental_setuplabel = (): string => 'Активация (разовая)';
export const settings_phonerental_insufficient = (p: { balance: string; total: string }): string =>
	`На балансе ${p.balance} ₽, нужно ${p.total} ₽. Пополните баланс, чтобы подключить номер.`;
export const settings_phonerental_topup = (): string => 'Пополнить баланс';
export const settings_phonerental_total = (): string => 'Спишется сейчас';
export const settings_phonerental_title = (): string => 'Заказать новый облачный номер';
export const settings_phonesource_sip_full = (): string => 'Свой SIP-транк';
export const settings_phonesource_forwarding_full = (): string => 'Перенаправление с вашего номера';
export const settings_phonesource_cloud_short = (): string => 'Облако';
export const settings_phonesource_cloud_full = (): string => 'Облачный номер';
export const settings_phonefwd_attaching = (): string => 'Подключаем номер-приёмник…';
export const settings_phonefwd_confirm = (p: { amount: string | number }): string => `Подключить за ${p.amount} ₽`;
export const settings_phone_copy_number = (): string => 'Скопировать номер';
export const settings_phonefwd_copy_dialcode = (): string => 'Скопировать код';
export const settings_phonefwd_descshort = (): string =>
	'У вас уже есть номер у оператора — настройте переадресацию и ассистент начнёт отвечать на входящие звонки.';
export const settings_phonefwd_instructions_carriers = (): string =>
	'Коды работают у МТС, Билайн, МегаФон, t2 и Yota. У других операторов найдите переадресацию в личном кабинете.';
export const settings_phonefwd_instructions_mts_caveat = (): string =>
	'У МТС с подключённой услугой «Интернет-звонки» эти коды не срабатывают — настройте переадресацию в личном кабинете оператора.';
export const settings_phonefwd_instructions_cancel = (p: { code: string | number }): string =>
	`Отменить все переадресации: ${p.code}`;
export const settings_phonefwd_instructions_step1 = (): string => '1. Выберите, какие звонки получит ассистент';
export const settings_phonefwd_guide_link = (): string => 'Пошаговый гид по переадресации для вашего оператора';
export const settings_phonefwd_instructions_step1_detail = (p: { marketed: string | number }): string =>
	`Наберите код нужного сценария на телефоне с номером ${p.marketed}. Остальные звонки продолжит принимать ваша команда.`;
export const settings_phonefwd_instructions_step2 = (): string => '2. Сделайте контрольный звонок';
export const settings_phonefwd_instructions_step2_detail = (p: { marketed: string | number }): string =>
	`Позвоните на ${p.marketed} с другого телефона и воспроизведите выбранный сценарий — должен ответить ассистент.`;
export const settings_phonefwd_mode_busy = (): string => 'Когда занято';
export const settings_phonefwd_mode_busy_hint = (): string => 'Ассистент отвечает, пока вы говорите по другой линии.';
export const settings_phonefwd_mode_no_answer = (): string => 'Только неотвеченные';
export const settings_phonefwd_mode_no_answer_hint = (): string =>
	'Сначала звонит ваш телефон. Ассистент подхватывает, только если никто не взял трубку.';
export const settings_phonefwd_mode_unconditional = (): string => 'Все звонки';
export const settings_phonefwd_mode_unconditional_hint = (): string => 'Ассистент отвечает на все входящие вместо вас.';
export const settings_phonefwd_mode_unreachable = (): string => 'Когда недоступен';
export const settings_phonefwd_mode_unreachable_hint = (): string =>
	'Ассистент отвечает, если телефон выключен или вне зоны.';
export const settings_phonefwd_recommended = (): string => 'Рекомендуем';
export const settings_phonefwd_instructions_success = (p: {
	marketed: string | number;
	receiver: string | number;
}): string =>
	`Номер-приёмник ${p.receiver} подключён. Осталось настроить переадресацию с ${p.marketed} — после этого ассистент начнёт принимать звонки.`;
export const settings_phonefwd_instructions_title = (): string => 'Настройте переадресацию у оператора';
export const settings_phonefwd_intro = (): string =>
	'Мы выдадим номер-приёмник, вы один раз настроите переадресацию у своего оператора. Можно передать ассистенту только неотвеченные звонки или все сразу — переносить номер не нужно.';
export const settings_phonefwd_marketed_hint = (): string =>
	'Тот номер, который видят ваши клиенты — мы только переадресуем входящие на наш номер-приёмник.';
export const settings_phonefwd_marketed_label = (): string => 'Ваш существующий номер у оператора';
export const settings_phonefwd_postattach_hint = (): string =>
	'После подключения покажем коды переадресации для вашего оператора. Звонки начнут поступать ассистенту сразу после её настройки.';
export const settings_phonefwd_receiver_region = (): string => 'Регион номера-приёмника';
export const settings_phonefwd_title = (): string => 'Подключить через переадресацию';
export const settings_phonefwd_showcode = (): string => 'Код переадресации';
export const settings_phonefwd_via = (p: { receiver: string | number }): string => `→ ${p.receiver}`;
export const settings_phonenumber = (): string => 'Номер телефона';
export const settings_phonenumber_addbyoc = (): string => 'Свой SIP-транк';
export const settings_phonenumber_addforwarding = (): string => 'Переадресация';
export const settings_phonenumber_addrented = (): string => 'Новый облачный номер';
export const settings_addnumber_goal_title = (): string => 'У вас уже есть рабочий номер?';
export const settings_addnumber_connect_title = (): string => 'Как подключить ваш номер?';
export const settings_addnumber_goal_new = (): string => 'Нет, нужен новый';
export const settings_addnumber_goal_new_desc = (): string => 'Закажем новый российский номер у оператора.';
export const settings_addnumber_goal_have = (): string => 'Да, у меня есть';
export const settings_addnumber_goal_have_desc = (): string => 'Подключим ваш существующий номер телефона.';
export const settings_addnumber_back = (): string => 'Назад';
export const settings_phonenumber_source = (): string => 'Источник';
export const settings_phonenumber_status_active = (): string => 'Активен';
export const settings_phonenumber_status_failed = (): string => 'Ошибка';
export const settings_phonenumber_status_pooled = (): string => 'В общем пуле';
export const settings_phonenumber_status_provisioning = (): string => 'Подключение';
export const settings_phonenumber_status_released = (): string => 'Отключён';
export const settings_phonenumber_status_suspended = (): string => 'Приостановлен';
export const settings_phonenumbers = (): string => 'Номера';
export const numbers_stat_total = (): string => 'Всего номеров';
export const numbers_stat_active = (): string => 'Активные';
export const numbers_stat_unassigned = (): string => 'Без ассистента';
export const numbers_stat_unassigned_hint = (): string => 'Звонки на них останутся без ответа';
export const numbers_subtitle = (): string => 'Куда звонят клиенты и с чего звоните вы.';
export const numbers_rental_fee = (p: { amount: string }): string => `Аренда: ${p.amount}/мес`;
export const numbers_rental_next_charge = (p: { date: string }): string => `Следующее списание: ${p.date}`;
export const numbers_rental_recover_until = (p: { date: string }): string =>
	`Пополните баланс до ${p.date}, чтобы сохранить номер`;
export const numbers_signature_title = (): string => 'Подпись звонка';
export const numbers_signature_lead = (): string =>
	'По закону операторы связи подписывают звонки бизнеса: вместо незнакомого номера клиент видит подпись.';
export const numbers_signature_preview_hint = (): string => 'Так звонок с облачного номера выглядит у клиента.';
export const numbers_signature_preview_hint_pending = (): string =>
	'Так звонок с облачного номера будет выглядеть у клиента.';
export const numbers_signature_current = (p: { label: string | number }): string => `Маркировка: «${p.label}»`;
export const numbers_signature_incoming = (): string => 'Входящий вызов';
export const numbers_signature_status_active = (): string => 'Активна';
export const numbers_signature_status_pending = (): string => 'На проверке';
export const numbers_signature_operator_note = (): string =>
	'Подпись присваивает оператор связи по данным абонента номера — для облачных номеров это аллоя, изменить её нельзя.';
export const numbers_signature_visibility = (): string =>
	'Видят абоненты МТС, Билайн и МегаФон; у t2 и Yota — пока нет. Вид зависит от телефона клиента.';
export const numbers_signature_byoc_note = (): string =>
	'Для своих SIP-номеров подпись настраивает ваш оператор связи.';
export const numbers_signature_own_brand = (): string =>
	'Чтобы клиенты видели название вашей компании, подключите свой номер.';
export const numbers_signature_connect_own = (): string => 'Подключить свой номер';
export const numbers_signature_open_preview = (): string => 'Как это видит клиент';
export const numbers_signature_answer = (): string => 'Ответить';
export const settings_remove = (): string => 'Удалить';
export const settings_renews_on = (p: { date: string | number }): string => `Продление ${p.date}`;
export const settings_role_admin = (): string => 'Администратор';
export const settings_role_member = (): string => 'Участник';
export const settings_role_owner = (): string => 'Владелец';
export const settings_role_viewer = (): string => 'Наблюдатель';
export const settings_rotate = (): string => 'Обновить';
export const settings_rotateapikey_title = (): string => 'Обновить API-ключ';
export const settings_sendinvite = (): string => 'Отправить приглашение';
export const settings_subtitle = (): string => 'Профиль, оплата, участники и доступы.';
export const settings_team = (): string => 'Участники';
export const settings_teammembers = (): string => 'Участники рабочего пространства';
export const settings_teammembersdesc = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} участник в вашем рабочем пространстве.`,
		few: `${p.count} участника в вашем рабочем пространстве.`,
		many: `${p.count} участников в вашем рабочем пространстве.`,
		other: `${p.count} участников в вашем рабочем пространстве.`
	});
export const settings_title = (): string => 'Аккаунт';
export const settings_trial_plan_name = (): string => 'Пробный период';
export const settings_trial_remaining = (): string => 'Осталось минут';
export const settings_typedelete = (p: { email: string }): string => `Введите ${p.email} для подтверждения`;
export const settings_unknownassistant = (): string => 'Неизвестный ассистент';
export const settings_unlimited = (): string => 'Без ограничений';
export const settings_updateemail = (): string => 'Обновить почту';
export const settings_updateemaildesc = (): string => 'Изменить адрес электронной почты, связанный с вашим профилем.';
export const settings_updatepassword = (): string => 'Обновить пароль';
export const settings_updatepassworddesc = (): string => 'Установить новый пароль для вашего профиля.';
export const settings_viewpricing = (): string => 'Посмотреть тарифы';
export const settings_workspace = (): string => 'Рабочее пространство';
export const settings_workspacedesc = (): string => 'Обновите название вашего рабочего пространства.';
export const settings_workspacename = (): string => 'Название';
export const settings_workspaceupdated = (): string => 'Рабочее пространство обновлено';
export const settings_year = (): string => 'год';
export const settings_you = (): string => 'Вы';
export const teams_createsubtitle = (): string => 'Объедините ассистентов, которые работают вместе.';
export const teams_createteam = (): string => 'Собрать команду';
export const teams_clone = (): string => 'Клонировать';
export const teams_test = (): string => 'Тестировать';
export const teams_testsavedentry = (p: { name: string }): string => `Тестовый звонок начнёт ${p.name}.`;
export const teams_testsavefirst = (): string => 'Сохраните команду, чтобы её протестировать.';
export const teams_delete = (): string => 'Удалить команду';
export const teams_deleteconfirm_description = (): string => 'Команда будет удалена. Ассистенты-участники сохранятся.';
export const teams_deleteconfirm_title = (): string => 'Удалить команду?';
export const teams_editsubtitle = (): string => 'Измените состав и описание команды.';
export const teams_empty_description = (): string =>
	'Объедините ассистентов в команду, чтобы они передавали разговор нужному специалисту.';
export const teams_empty_title = (): string => 'Пока нет команд';
export const teams_form_description = (): string => 'Описание';
export const teams_form_descriptionplaceholder = (): string => 'Чем занимается эта команда';
export const teams_form_carddesc = (): string => 'Название, описание и состав команды.';
export const teams_form_entry = (): string => 'Кто начнёт разговор';
export const teams_form_entrybadge = (): string => 'Начинает разговор';
export const teams_form_entryhint = (): string => 'Для входящих звонков назначьте этого ассистента нужному номеру.';
export const teams_form_inotherteam = (): string => 'в другой команде — будет перемещён';
export const teams_form_members = (): string => 'Участники команды';
export const teams_form_membershint = (): string =>
	'Выберите ассистентов, которые будут передавать разговор друг другу.';
export const teams_form_name = (): string => 'Название';
export const teams_form_nameplaceholder = (): string => 'Например: Отдел продаж';
export const teams_form_noassistants = (): string => 'Сначала создайте ассистентов, чтобы добавить их в команду.';
export const teams_form_noknowledge = (): string => 'Без файлов знаний';
export const teams_form_noknowledgehint = (): string =>
	'Если нужны ответы по документам, добавьте файлы в настройках этих ассистентов.';
export const teams_memberscount = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} участник`,
		few: `${p.count} участника`,
		many: `${p.count} участников`,
		other: `${p.count} участников`
	});
export const teams_new_title = (): string => 'Новая команда';
export const teams_templates_title = (): string => 'Начните с шаблона';
export const teams_templates_description = (): string =>
	'Команда с готовыми ролями. Добавьте каждому ассистенту инструкции о вашей компании.';
export const teams_orcreatemanually = (): string => 'Или соберите команду вручную';
export const teams_profiles_description = (): string => 'Настройте инструкции и знания каждого ассистента.';
export const teams_profiles_title = (): string => 'Профили ассистентов';
export const teams_searchplaceholder = (): string => 'Поиск по названию...';
export const teams_subtitle = (): string => 'Группы ассистентов, которые передают звонок друг другу.';
export const teams_title = (): string => 'Команды';
export const toasts_assistantcloned = (): string => 'Ассистент клонирован';
export const toasts_assistantcreated = (): string => 'Ассистент добавлен';
export const toasts_assistantdeleted = (): string => 'Ассистент удалён';
export const toasts_assistantupdated = (): string => 'Ассистент обновлён';
export const toasts_teamcloned = (): string => 'Команда клонирована';
export const toasts_teamcreated = (): string => 'Команда создана';
export const toasts_teamfromtemplate = (): string => 'Команда создана из шаблона';
export const toasts_teamdeleted = (): string => 'Команда удалена';
export const toasts_teamupdated = (): string => 'Команда обновлена';
export const toasts_callcancelled = (): string => 'Звонок отменён';
export const toasts_callhungup = (): string => 'Звонок завершён';
export const toasts_callinitiated = (): string => 'Звонок запущен';
export const toasts_callsexported = (): string => 'Звонки экспортированы';
export const toasts_campaigncloned = (): string => 'Кампания клонирована';
export const toasts_campaigncreated = (): string => 'Кампания создана';
export const toasts_campaigndeleted = (): string => 'Кампания удалена';
export const toasts_campaignpaused = (): string => 'Кампания приостановлена';
export const toasts_campaignrerun = (): string => 'Кампания сброшена для повторного запуска';
export const toasts_campaignstarted = (): string => 'Кампания запущена';
export const toasts_campaignstopped = (): string => 'Кампания остановлена';
export const toasts_campaignupdated = (): string => 'Кампания обновлена';
export const toasts_documentdeleted = (): string => 'Документ удалён';
export const toasts_documentfailed = (p: { name: string | number }): string => `Не удалось обработать ${p.name}`;
export const toasts_documentready = (p: { name: string | number }): string => `${p.name} готов`;
export const toasts_documentsuploaded = (p: { count: string | number; label: string | number }): string =>
	`Загружено: ${p.count} ${p.label}`;
export const toasts_phonenumberrented = (): string => 'Номер подключён и активен';
export const toasts_phonenumberdeleted = (): string => 'Номер телефона удалён';
export const toasts_phonenumberupdated = (): string => 'Номер телефона обновлён';
export const toasts_sipattached = (): string => 'SIP-транк подключён, номер активирован';
export const toasts_sipattached_pending = (): string => 'Запрос на подключение принят — проверяем регистрацию';
export const toasts_sipattachfailed_title = (): string => 'Подключение не удалось';
export const toasts_sippasswordrotated = (): string => 'SIP-пароль обновлён, транк переподключён';
export const toasts_sipretried_active = (): string => 'Транк переподключён';
export const toasts_sipretried_failed = (): string => 'Повторное подключение не прошло';
export const toasts_recordingdownloaded = (): string => 'Запись скачана';
export const toasts_transcriptdownloaded = (): string => 'Расшифровка скачана';
export const toasts_uploadfaileddetails = (p: {
	count: string | number;
	label: string | number;
	names: string | number;
}): string => `Ошибка загрузки (${p.count} ${p.label}): ${p.names}`;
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
export const whisper_sending = (): string => 'Доставляем подсказку…';
export const whisper_checking = (): string => 'Проверяем доступность подсказок…';
export const whisper_delivered = (): string => 'Подсказка доставлена в контекст ассистента';
export const whisper_unavailable = (): string => 'Ассистент сейчас не может принять подсказку';
export const whisper_failed = (): string => 'Не удалось подтвердить доставку подсказки';
export const whisper_timeout = (): string => 'Доставка не подтверждена за отведённое время';
export const whisper_role_required = (): string => 'Подсказки доступны владельцу и администратору';
export const whisper_delivery_boundary = (): string =>
	'Подсказка не озвучивается клиенту. Доставка не гарантирует, что ассистент её выполнит';
export const calls_snapshot_enabled = (): string => 'Включена';
export const calls_snapshot_disabled = (): string => 'Отключена';
export const calls_snapshot_assistant_first = (): string => 'Ассистент начинает разговор';
export const calls_snapshot_caller_first = (): string => 'Ассистент ждёт клиента';
export const calls_snapshot_full_instructions = (): string => 'Полные инструкции звонка';
export const calls_snapshot_mcp = (): string => 'MCP-серверы';
export const calls_snapshot_access_all = (): string => 'Без ограничения списка подключений';
export const calls_snapshot_access_none = (): string => 'Доступ отключён';
export const calls_snapshot_access_selected = (p: { count: number }): string => `Выбрано подключений: ${p.count}`;
export const calls_snapshot_access_boundary = (): string =>
	'Настройки сохранены на момент звонка. Список доступа не подтверждает готовность подключений или выполнение действий';
export const assistants_capabilities_check = (): string => 'Проверить действия';
export const assistants_capabilities_inventory = (): string => 'Доступные действия';
export const assistants_capabilities_saved_only = (): string =>
	'Проверяется сохранённая конфигурация. Несохранённые изменения формы не учитываются';
export const assistants_capabilities_boundary = (): string =>
	'Снимок текущего каталога сервера, не гарантия доступности или результата в следующем звонке';
export const assistants_capabilities_issues = (): string => 'Проблемы подключений';
export const assistants_capabilities_empty = (): string => 'В текущем каталоге нет действий';
export const assistants_capabilities_reads = (): string => 'Читает данные';
export const assistants_capabilities_writes = (): string => 'Изменяет данные';
export const assistants_capabilities_may_write = (): string => 'Может изменять данные';
export const assistants_capabilities_unavailable = (): string => 'Подключение недоступно';
export const assistants_capabilities_unsupported = (): string => 'Неподдерживаемая схема';
export const assistants_capabilities_ambiguous = (): string => 'Совпадают имена действий';
export const assistants_capabilities_connection_limit = (): string => 'Достигнут лимит подключений';
export const assistants_capabilities_catalog_limit = (): string => 'Достигнут лимит каталога';
export const assistants_capabilities_limits = (): string => 'Технические ограничения';
export const assistants_capabilities_resource_limits = (p: {
	tools: number;
	bytes: number;
	maxBytes: number;
	concurrent: number;
	attempts: number;
}): string =>
	`Каталог: до ${p.tools} действий, ${p.bytes} из ${p.maxBytes} байт. В звонке: до ${p.concurrent} одновременных обращений и ${p.attempts} попыток. Это пределы ресурсов, не показатель качества ответов`;
export const assistants_capabilities_write_limits = (p: { writes: number; unclassified: number }): string =>
	`Отдельные лимиты на звонок: классифицированные изменения — ${p.writes}, обращения без классификации — ${p.unclassified}. Действия без сведений о записи могут изменять данные`;
export const settings_partner = (): string => 'Партнёрство';
export const partner_referrallink = (): string => 'Реферальная ссылка';
export const partner_referralhint = (): string =>
	'Клиенты, зарегистрировавшиеся по этой ссылке, автоматически закрепляются за вами.';
export const partner_copy = (): string => 'Скопировать';
export const partner_tier = (): string => 'Уровень';
export const partner_tier_consultant = (): string => 'Консультант';
export const partner_tier_integrator = (): string => 'Интегратор';
export const partner_tier_strategist = (): string => 'Стратег';
export const partner_share = (): string => 'ваша доля';
export const partner_tonexttier = (): string => 'до следующего уровня';
export const partner_toptier = (): string => 'Максимальный уровень';
export const partner_levelrisesnextmonth = (): string => 'Порог пройден — уровень повысится со следующего месяца';
export const partner_levelhelduntil = (until: string): string => `Уровень сохраняется до ${until}`;
export const partner_leveltoregain = (amount: string): string =>
	`Верните Active MRR до ${amount}, чтобы сохранить уровень`;
export const partner_customers = (): string => 'Приведённые клиенты';
export const partner_customershint = (): string => 'Кто пришёл по вашей ссылке и сколько принёс за месяц.';
export const partner_col_customer = (): string => 'Клиент';
export const partner_col_spend = (): string => 'Оплатил за месяц';
export const partner_col_commission = (): string => 'Ваша комиссия';
export const partner_starterbonus = (): string => 'Стартовый бонус';
export const partner_nocustomers = (): string => 'Пока нет приведённых клиентов — поделитесь ссылкой выше.';
export const partner_accrued = (): string => 'Начислено за месяц';
export const partner_accrued_estimate = (): string => 'Оценка — обновляется до закрытия периода';
export const partner_col_share = (): string => 'Доля';
export const partner_statements = (): string => 'Отчёты и выплаты';
export const partner_statementshint = (): string => 'Подтверждённые комиссии по завершённым месяцам.';
export const partner_col_period = (): string => 'Период';
export const partner_col_amount = (): string => 'Сумма';
export const partner_col_payable = (): string => 'К выплате';
export const partner_col_carry = (): string => 'Перенос';
export const partner_carry_breakdown = (p: { gross: string; carry: string }): string =>
	`${p.gross} − перенос ${p.carry}`;
export const partner_col_status = (): string => 'Статус';
export const partner_status_confirmed = (): string => 'Подтверждён';
export const partner_status_paid = (): string => 'Выплачено';
export const partner_nostatements = (): string =>
	'Закрытых периодов пока нет — первый отчёт появится после закрытия месяца.';
export const partner_col_currency = (): string => 'Валюта';
export const partner_col_paiddate = (): string => 'Дата выплаты';
export const partner_downloadcsv = (): string => 'Скачать CSV';

export const mcpservers_auth = (): string => 'Авторизация';
export const mcpservers_authhelp = (): string =>
	'Как сервер вас узнаёт. Готовые серверы вендоров часто требуют свои заголовки, а не Bearer-токен.';
export const mcpservers_auth_bearer = (): string => 'Bearer-токен';
export const mcpservers_auth_headers = (): string => 'Свои заголовки';
export const mcpservers_auth_none = (): string => 'Без авторизации';
export const mcpservers_headers = (): string => 'Заголовки';
export const mcpservers_headershelp = (): string =>
	'Имя и значение — как указано в документации сервера. Например, X-Auth-Token и X-Account-Name.';
export const mcpservers_headername = (): string => 'Имя заголовка';
export const mcpservers_headervalue = (): string => 'Значение';
export const mcpservers_addheader = (): string => 'Добавить заголовок';

export const playground_realwrites = (): string =>
	'Существующие записи ассистент не изменит и не отменит — тестовый звонок безопасен. Новая запись или лид создастся по-настоящему, с пометкой «[ТЕСТ]»: так её легко найти и удалить после проверки.';
export const live_listenunavailable = (): string => 'Прослушивание недоступно';
