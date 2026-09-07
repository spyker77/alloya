import { plural } from './plural';

export const aria_loading = (): string => 'Загрузка';
export const aria_navigating = (): string => 'Загрузка страницы';
export const aria_navigation = (): string => 'Основная навигация';
export const auth_backtologin = (): string => 'Вернуться обратно';
export const auth_capslockon = (): string => 'Включён Caps Lock';
export const auth_checkspam = (): string => 'Проверьте папку «Спам» или';
export const auth_checkyouremail = (): string => 'Проверьте почту';
export const auth_checkyouremail_desc = (): string =>
	'Если профиль с такой почтой существует, мы отправили ссылку для сброса пароля.';
export const auth_confirmnewpassword = (): string => 'Подтвердите новый пароль';
export const auth_confirmpassword = (): string => 'Подтвердите пароль';
export const auth_consent_marketing = (): string => 'Я хочу получать новости и рекламные материалы.';
export const auth_consent_pd_link_conjunction = (): string => 'и принимаю';
export const auth_consent_pd_prefix = (): string => 'Я соглашаюсь на';
export const auth_consent_privacy = (): string => 'обработку персональных данных';
export const auth_consent_required = (): string => 'Подтвердите согласие на обработку персональных данных';
export const auth_consent_terms = (): string => 'условия использования';
export const auth_createaccount = (): string => 'Создать профиль';
export const auth_didntreceive = (): string => 'Не получили письмо?';
export const auth_email = (): string => 'Электронная почта';
export const auth_emailplaceholder = (): string => 'you@example.com';
export const auth_forgotpassword = (): string => 'Забыли пароль?';
export const auth_forgotpassword_subtitle = (): string => 'Введите свою почту, и мы отправим ссылку для сброса.';
export const auth_forgotpassword_title = (): string => 'Забыли пароль?';
export const auth_hasaccount = (): string => 'Уже есть профиль?';
export const auth_hidepassword = (): string => 'Скрыть пароль';
export const auth_passwordsmatch = (): string => 'Пароли совпадают';
export const auth_passwordsmismatch_inline = (): string => 'Пароли не совпадают';
export const auth_verifyemail = (): string => 'Подтверждение почты';
export const auth_verifyemail_subtitle = (p: { email: string }): string =>
	`Подтвердите адрес ${p.email}, чтобы открыть звонки на реальные номера, аренду номеров и оплату.`;
export const auth_verifyemail_btn = (): string => 'Подтвердить почту';
export const auth_verifyingemail = (): string => 'Подтверждаем…';
export const auth_verifyemail_done = (): string => 'Почта подтверждена';
export const auth_verifyemail_done_desc = (): string =>
	'Спасибо! Теперь вам доступны звонки на реальные номера, аренда номеров и оплата.';
export const auth_verifyemail_invalid = (): string => 'Не удалось открыть ссылку';
export const auth_verifyemail_invalid_desc = (): string =>
	'Возможно, ссылка устарела или прервалась связь. Попробуйте ещё раз — а за новым письмом войдите в кабинет.';
export const auth_verifyemail_resend = (): string => 'Отправить письмо ещё раз';
export const auth_verifyemail_sending = (): string => 'Отправляем…';
export const auth_verifyemail_retry = (): string => 'Попробовать ещё раз';
export const auth_verifyemail_loading = (): string => 'Проверяем ссылку…';
export const auth_verifyemail_resent = (): string => 'Если адрес ждёт подтверждения, письмо уже в пути.';
export const auth_verifyemail_todashboard = (): string => 'Перейти в кабинет';
export const auth_invalidresetlink = (): string => 'Недействительная или просроченная ссылка';
export const auth_invalidresetlink_desc = (): string =>
	'Срок действия ссылки мог истечь, или она уже была использована.';
export const auth_invitedetected = (): string => 'Вас пригласили в рабочее пространство';
export const auth_loginsubtitle = (): string => 'Войдите в свой профиль.';
export const auth_loginwithinvite = (): string => 'Войдите, чтобы присоединиться к рабочему пространству';
export const auth_onboarding_title = (): string => 'Выберите, как продолжить';
export const auth_onboarding_desc = (): string =>
	'Ваш профиль сохранён. Присоединитесь по приглашению или создайте новое рабочее пространство.';
export const auth_onboarding_create_title = (): string => 'Создать рабочее пространство';
export const auth_onboarding_workspace_name = (): string => 'Название рабочего пространства';
export const auth_onboarding_workspace_placeholder = (): string => 'Моя компания';
export const auth_onboarding_create = (): string => 'Создать и продолжить';
export const auth_onboarding_or_join = (): string => 'или присоединитесь к команде';
export const auth_onboarding_invite_code = (): string => 'Код приглашения';
export const auth_onboarding_invite_placeholder = (): string => 'Вставьте код из приглашения';
export const auth_onboarding_join = (): string => 'Присоединиться';
export const auth_name = (): string => 'Имя';
export const auth_nameplaceholder = (): string => 'Иван Иванов';
export const auth_newpassword = (): string => 'Новый пароль';
export const auth_noaccount = (): string => 'Нет профиля?';
export const auth_password = (): string => 'Пароль';
export const auth_passwordresetdone = (): string => 'Пароль сброшен';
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
export const auth_showpassword = (): string => 'Показать пароль';
export const auth_signin = (): string => 'Войти';
export const auth_signingin = (): string => 'Вход...';
export const auth_signup = (): string => 'Зарегистрироваться';
export const auth_welcomeback = (): string => 'С возвращением';
export const common_actions = (): string => 'Действия';
export const common_add = (): string => 'Добавить';
export const common_cancel = (): string => 'Отмена';
export const common_calls_count = (p: { count: number }): string =>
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
export const common_copied = (): string => 'Скопировано';
export const common_copylink = (): string => 'Копировать ссылку';
export const common_create = (): string => 'Создать';
export const common_default = (): string => 'По умолчанию';
export const common_delete = (): string => 'Удалить';
export const common_document = (): string => 'документ';
export const common_documents = (): string => 'документы';
export const common_done = (): string => 'Готово';
export const common_edit = (): string => 'Редактировать';
export const common_file = (): string => 'файл';
export const common_file_too_large = (p: { maxMb: number }): string => `Файл слишком большой. Максимум ${p.maxMb} МБ.`;
export const common_files = (): string => 'файлы';
export const common_from = (): string => 'От';
export const common_goback = (): string => 'Назад';
export const common_home = (): string => 'Главная';
export const common_max_files_exceeded = (p: { max: number }): string =>
	`Можно загрузить не более ${p.max} файлов за раз.`;
export const common_noresults = (): string => 'Ничего не найдено';
export const common_phone_placeholder = (): string => '999 123-45-67';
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
export const common_unsupported_file_type = (): string => 'Неподдерживаемый тип файла';
export const common_view = (): string => 'Просмотр';
export const common_viewall = (): string => 'Показать все';
export const errors_accessdenied = (): string => 'Доступ запрещён';
export const errors_accessdenieddesc = (): string => 'У вас нет прав для доступа к этому ресурсу.';
export const errors_assistantnotfound = (): string => 'Ассистент не найден';
export const errors_copy_failed = (): string => 'Не удалось скопировать — скопируйте вручную.';
export const errors_failedtocancelcall = (): string => 'Не удалось отменить звонок';
export const errors_failedtoclone = (): string => 'Не удалось дублировать ассистента';
export const errors_failedtoclonecampaign = (): string => 'Не удалось дублировать кампанию';
export const errors_failedtocloneteam = (): string => 'Не удалось клонировать команду';
export const errors_failedtocreate = (): string => 'Не удалось создать';
export const errors_failedtoattachsip = (): string => 'Не удалось подключить SIP-транк';
export const errors_failedtocreatephonenumber = (): string => 'Не удалось добавить номер телефона';
export const errors_failedtodelete = (): string => 'Не удалось удалить';
export const errors_failedtodeletedocument = (): string => 'Не удалось удалить документ';
export const errors_failedtodeletephonenumber = (): string => 'Не удалось удалить номер телефона';
export const errors_failedtodownload = (): string => 'Не удалось скачать запись';
export const errors_failedtohangup = (): string => 'Не удалось завершить звонок';
export const errors_failedtoinitiatecall = (): string => 'Не удалось начать звонок';
export const errors_failedtoloadassistants = (): string => 'Не удалось загрузить ассистентов';
export const errors_failedtoloadcall = (): string => 'Не удалось загрузить звонок';
export const errors_failedtoloadcalls = (): string => 'Не удалось загрузить звонки';
export const errors_failedtoloadcampaigns = (): string => 'Не удалось загрузить кампании';
export const errors_failedtoloaddata = (): string => 'Не удалось загрузить данные';
export const errors_failedtosendwhisper = (): string => 'Не удалось отправить подсказку';
export const errors_failedtostarttestcall = (): string => 'Не удалось начать тестовый звонок';
export const errors_failedtoupdate = (): string => 'Не удалось обновить';
export const errors_failedtoupdatephonenumber = (): string => 'Не удалось обновить номер телефона';
export const errors_generic = (): string => 'Что-то пошло не так. Попробуйте снова.';
export const errors_initiatedemocall = (): string => 'Не удалось начать демо-звонок';
export const errors_invalidphone = (): string => 'Некорректный номер телефона';
export const errors_invalidrequest = (): string => 'Некорректный запрос';
export const errors_loadingdata = (): string => 'Не удалось загрузить данные';
export const errors_connectionerror = (): string => 'Ошибка соединения';
export const errors_networkconnect = (): string => 'Не удалось подключиться';
export const errors_networkreconnect = (): string => 'Не удалось подключиться после нескольких попыток';
export const errors_pagenotfound = (): string => 'Страница не найдена';
export const errors_pagenotfounddesc = (): string => 'Запрашиваемая страница не существует или была перемещена.';
export const errors_requestfailed = (p: { code: number }): string => `Ошибка запроса (код ${p.code})`;
export const errors_servererror = (): string => 'Ошибка сервера';
export const errors_servererrordesc = (): string => 'Возникла проблема при обработке запроса. Попробуйте позже.';
export const errors_servernotresponding = (): string => 'Сервер не отвечает. Попробуйте ещё раз.';
export const errors_serviceunavailable = (): string => 'Сервис временно недоступен';
export const errors_unexpectederror = (): string => 'Произошла непредвиденная ошибка.';
export const errors_validationerror = (): string => 'Проверьте введённые данные';
export const errors_verticalnotfound = (): string => 'Отраслевое решение не найдено';
export const markdown_nothingtopreview = (): string => 'Нечего показать';
export const messagelist_scrolltolatest = (): string => 'К последнему сообщению';
export const nav_assistants = (): string => 'Ассистенты';
export const nav_calls = (): string => 'Звонки';
export const nav_campaigns = (): string => 'Кампании';
export const nav_collapsesidebar = (): string => 'Свернуть меню';
export const nav_darkmode = (): string => 'Ночь';
export const nav_dashboard = (): string => 'Сводка';
export const nav_expandsidebar = (): string => 'Развернуть меню';
export const nav_integrations = (): string => 'Интеграции';
export const nav_knowledge = (): string => 'Знания';
export const nav_lightmode = (): string => 'День';
export const nav_live = (): string => 'Мониторинг';
export const nav_logout = (): string => 'Выйти';
export const nav_mainnavigation = (): string => 'Основная навигация';
export const nav_search = (): string => 'Поиск';
export const nav_account = (): string => 'Аккаунт';
export const nav_numbers = (): string => 'Номера';
export const nav_sidebar = (): string => 'Боковое меню';
export const nav_teams = (): string => 'Команды';
export const pagination_firstpage = (): string => 'Первая страница';
export const pagination_lastpage = (): string => 'Последняя страница';
export const pagination_nextpage = (): string => 'Следующая страница';
export const pagination_page = (p: { current: string | number; total: string | number }): string =>
	`Страница ${p.current} из ${p.total}`;
export const pagination_previouspage = (): string => 'Предыдущая страница';
export const pagination_showing = (p: { from: string | number; to: string | number; total: string | number }): string =>
	`Показано ${p.from}–${p.to} из ${p.total}`;
export const settings_backtodashboard = (): string => 'Назад на главную';
export const settings_invitecoderequired = (): string =>
	'Для присоединения к рабочему пространству необходим код приглашения';
export const settings_joinedworkspace = (): string => 'Вы присоединились к рабочему пространству. Перенаправление...';
export const settings_joiningworkspace = (): string => 'Присоединение к рабочему пространству...';
export const settings_joinworkspacedesc = (): string =>
	'Вас пригласили присоединиться к командному рабочему пространству.';
export const settings_joinworkspacetitle = (): string => 'Присоединиться к рабочему пространству';
export const settings_noinvitecode = (): string =>
	'Код приглашения не указан. Используйте действительную ссылку-приглашение.';
export const settings_passwordmismatch = (): string => 'Пароли не совпадают';
export const settings_signintojoin = (): string => 'Войдите или создайте профиль, чтобы принять приглашение';
export const settings_tryagain = (): string => 'Попробовать снова';
export const time_days = (): string => 'дней';
export const trial_banner_atcap_body = (): string =>
	'Вы использовали все включённые минуты. Оформите подписку, чтобы возобновить звонки.';
export const trial_banner_atcap_heading = (): string => 'Пробный период исчерпан';
export const trial_banner_cta_subscribe = (): string => 'Оформить подписку';
export const trial_banner_dismiss = (): string => 'Скрыть';
export const trial_banner_ending_body = (p: { included: string | number; remaining: string | number }): string =>
	`Осталось ${p.remaining} из ${p.included} минут. Оформите подписку, чтобы продолжить без перерыва.`;
export const trial_banner_ending_heading = (): string => 'Пробный период скоро закончится';
export const meta_titlesuffix = (): string => 'аллоя';
export const website_pricing_tier_annual_note = (params: { form: 'short' | 'full' }): string =>
	params.form === 'short' ? '2 месяца бесплатно' : '2 месяца бесплатно при оплате за год';
export const website_pricing_tier_annual_total = (params: { amount: string }): string =>
	`Оплата за год — ${params.amount}`;
export const website_pricing_toggle_annual = (): string => 'Ежегодно';
export const website_pricing_toggle_monthly = (): string => 'Ежемесячно';
export const push_fallback_body = (): string => 'Откройте приложение, чтобы посмотреть';
export const push_fallback_title = (): string => 'аллоя';
