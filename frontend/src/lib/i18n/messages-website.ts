import { PRICING_TIERS } from '#lib/data/pricing.js';
import { formatPriceMajor } from '#lib/utils/format.js';
import { plural } from './plural';

export const website_about_founder1_bio = (): string =>
	'Я отвечаю за то, чтобы аллоя помогала вашему бизнесу. Обсудить задачу, запуск или партнёрство — смело пишите мне.';
export const website_about_founder1_name = (): string => 'Евгений Покаташкин';
export const website_about_founder1_role = (): string => 'Сооснователь и CEO';
export const website_about_founder2_bio = (): string =>
	'Я отвечаю за скорость ответа, надёжность и качество разговора. Вопросы по API, безопасности или интеграциям — ко мне.';
export const website_about_founder2_name = (): string => 'Евгений Саутин';
export const website_about_founder2_role = (): string => 'Сооснователь и CTO';
export const website_about_hero_subtitle = (): string => '*можно написать напрямую';
export const website_about_hero_title = (): string => 'Знакомьтесь. Мы на связи.';
export const website_about_location_description = (): string =>
	'Данные звонков — в России. Нейросети Яндекса — для распознавания и голоса.';
export const website_about_location_title = (): string => 'Россия';
export const website_about_meta_description = (): string =>
	'Познакомьтесь с командой, создавшей голосовых ИИ-ассистентов для бизнеса. Миссия: ИИ, который действительно работает по телефону.';
export const website_about_meta_title = (): string => 'О нас · аллоя';
export const website_about_mission_description = (): string =>
	'Малому бизнесу нужна помощь со звонками, а не ещё одна система, которой нужно управлять. Мы создаём ИИ-сотрудников, которым можно поручить разговор.';
export const website_about_values_humanity_description = (): string =>
	'Клиенту нужен ответ, а не меню. Ассистенту можно объяснить вопрос своими словами, уточнить детали и поправить себя.';
export const website_about_values_humanity_title = (): string => 'Человечность';
export const website_about_values_reliability_description = (): string =>
	'Звонки не заканчиваются вместе с рабочим днём. аллоя отвечает круглосуточно, а история разговора остаётся в кабинете.';
export const website_about_values_reliability_title = (): string => 'Всегда на связи';
export const website_about_values_simplicity_description = (): string =>
	'Выберите роль, расскажите о бизнесе и проверьте ассистента в пробном звонке. Без программиста и проекта внедрения.';
export const website_about_values_simplicity_title = (): string => 'Простота';
export const website_about_values_title = (): string => 'Во что мы верим.';
export const website_assistants_keyfeatures = (): string => 'Что берёт на себя';
export const website_assistants_relatedroles_title = (): string => 'Другие роли.';
export const website_assistants_roles_appointment_aboutdescription = (): string =>
	'Пока вы с клиентом, аллоя отвечает следующему: объясняет услуги и уточняет пожелания. Подключите систему записи — ассистент сможет проверять свободное время, оформлять и переносить визиты.';
export const website_assistants_roles_appointment_abouttitle = (): string => 'Записывает, пока вы принимаете.';
export const website_assistants_roles_appointment_features_f1 = (): string =>
	'Услуга, время и контакты в одном разговоре';
export const website_assistants_roles_appointment_features_f2 = (): string => 'Запись и перенос в подключённой системе';
export const website_assistants_roles_appointment_features_f3 = (): string => 'Пожелания клиента в истории звонка';
export const website_assistants_roles_appointment_metadescription = (): string =>
	'аллоя принимает звонки и собирает заявки на приём. Для проверки свободного времени и записи подключите систему бронирования.';
export const website_assistants_roles_appointment_metatitle = (): string => 'ИИ-ассистент для записи на приём';
export const website_assistants_roles_appointment_name = (): string => 'Запись на приём';
export const website_assistants_roles_appointment_tagline = (): string =>
	'Клиенту — удобное время. Вам — меньше звонков.';
export const website_assistants_roles_confirmation_aboutdescription = (): string =>
	'Заказ, бронь, визит — аллоя позвонит по вашему списку и уточнит, всё ли в силе. Ответы останутся в итогах звонков, а изменения можно внести в подключённую систему.';
export const website_assistants_roles_confirmation_abouttitle = (): string => 'Всё в силе? аллоя уточнит.';
export const website_assistants_roles_confirmation_features_f1 = (): string =>
	'Обзвон по вашему списку заказов и визитов';
export const website_assistants_roles_confirmation_features_f2 = (): string =>
	'Обновление данных в подключённой системе';
export const website_assistants_roles_confirmation_features_f3 = (): string =>
	'Списком после обзвона: подтвердил, перенёс, не ответил';
export const website_assistants_roles_confirmation_metadescription = (): string =>
	'аллоя звонит клиентам, уточняет детали заказа или визита и сохраняет ответы. Обновление статуса — при подключении вашей системы.';
export const website_assistants_roles_confirmation_metatitle = (): string =>
	'Подтверждение заказов и записей по телефону с ИИ';
export const website_assistants_roles_confirmation_name = (): string => 'Подтверждение';
export const website_assistants_roles_confirmation_tagline = (): string => 'Подтверждения — без вечера на телефоне.';
export const website_assistants_roles_custom_aboutdescription = (): string =>
	'Не нашли свою роль? Соберите её сами. Задайте задачи и манеру общения, добавьте документы и подключите нужные системы. Ассистент — под ваш бизнес, а не наоборот.';
export const website_assistants_roles_custom_abouttitle = (): string => 'Ваши правила, ваш ассистент.';
export const website_assistants_roles_custom_features_f1 = (): string =>
	'Напишите свои инструкции с динамическими переменными';
export const website_assistants_roles_custom_features_f2 = (): string => 'Голос и манера общения под ваш бренд';
export const website_assistants_roles_custom_features_f3 = (): string =>
	'База знаний и подключённые системы под ваши задачи';
export const website_assistants_roles_custom_metadescription = (): string =>
	'Настройте ИИ-ассистента для звонков под свой бизнес: инструкции, голос и база знаний. Подключите номер и проверьте, как он отвечает клиентам.';
export const website_assistants_roles_custom_metatitle = (): string => 'Свой голосовой ИИ-ассистент для бизнеса';
export const website_assistants_roles_custom_name = (): string => 'Свой';
export const website_assistants_roles_custom_tagline = (): string => 'Ваши правила. Ваш голос. Ваш процесс.';
export const website_assistants_roles_qualification_aboutdescription = (): string =>
	'Что нужно клиенту, какой у него бюджет и когда нужен результат? аллоя выясняет это в разговоре. Менеджер открывает итог и начинает с дела, а не с вопросов, которые уже задавали.';
export const website_assistants_roles_qualification_abouttitle = (): string => 'Менеджеру — суть. Клиенту — внимание.';
export const website_assistants_roles_qualification_features_f1 = (): string => 'Вопросы по вашим критериям';
export const website_assistants_roles_qualification_features_f2 = (): string =>
	'Потребности, бюджет и сроки в итогах звонка';
export const website_assistants_roles_qualification_features_f3 = (): string =>
	'Перевод на менеджера по вашим правилам';
export const website_assistants_roles_qualification_metadescription = (): string =>
	'аллоя выясняет потребности, бюджет и сроки по вашим вопросам. Ответы и итог звонка помогают менеджеру понять, с кем продолжить разговор.';
export const website_assistants_roles_qualification_metatitle = (): string => 'Квалификация клиентов по телефону с ИИ';
export const website_assistants_roles_qualification_name = (): string => 'Квалификация клиентов';
export const website_assistants_roles_qualification_tagline = (): string =>
	'Узнайте главное до разговора с менеджером.';
export const website_assistants_roles_reactivation_aboutdescription = (): string =>
	'Клиент пропал — но не обязательно ушёл. аллоя позвонит по вашему списку, узнает причину и расскажет о ваших предложениях. Вы увидите, кто готов вернуться и что мешает остальным.';
export const website_assistants_roles_reactivation_abouttitle = (): string => 'Верните тех, кто уже вас знает.';
export const website_assistants_roles_reactivation_features_f1 = (): string => 'Обзвон клиентов по вашему списку';
export const website_assistants_roles_reactivation_features_f2 = (): string => 'Предложения и акции по вашим условиям';
export const website_assistants_roles_reactivation_features_f3 = (): string =>
	'Причина ухода словами клиента, а не догадкой';
export const website_assistants_roles_reactivation_metadescription = (): string =>
	'аллоя звонит клиентам, которые давно не возвращались, выясняет причины и рассказывает о ваших предложениях. Ответы остаются в истории звонка.';
export const website_assistants_roles_reactivation_metatitle = (): string =>
	'Возврат клиентов: обзвон с ИИ-ассистентом';
export const website_assistants_roles_reactivation_name = (): string => 'Реактивация клиентов';
export const website_assistants_roles_reactivation_tagline = (): string => 'Напомните о себе тем, кто уже вас знает.';
export const website_assistants_roles_reminder_aboutdescription = (): string =>
	'Визит, оплата, важный срок — аллоя напомнит по телефону и выслушает ответ. Клиенту нужно перенести визит? В подключённой системе ассистент проверит варианты и оформит изменение.';
export const website_assistants_roles_reminder_abouttitle = (): string => 'Пусть забывают реже.';
export const website_assistants_roles_reminder_features_f1 = (): string => 'Обзвон к нужной дате и времени';
export const website_assistants_roles_reminder_features_f2 = (): string =>
	'Итоги разговора и договорённости с клиентом';
export const website_assistants_roles_reminder_features_f3 = (): string => 'Перенос визита через подключённую систему';
export const website_assistants_roles_reminder_metadescription = (): string =>
	'аллоя напоминает клиентам о визитах, оплате и важных сроках. Запланируйте обзвон и получите результаты разговоров, а не только отметки о дозвоне.';
export const website_assistants_roles_reminder_metatitle = (): string => 'Напоминания клиентам по телефону с ИИ';
export const website_assistants_roles_reminder_name = (): string => 'Напоминания';
export const website_assistants_roles_reminder_tagline = (): string => 'Напомнит вовремя. Узнает, всё ли в силе.';
export const website_assistants_roles_sales_aboutdescription = (): string =>
	'аллоя рассказывает о вашем предложении, уточняет потребности и разбирает возражения. Входящий звонок или обзвон по списку — менеджер получает суть разговора и следующий шаг.';
export const website_assistants_roles_sales_abouttitle = (): string => 'Интерес есть. Не оставляйте его на потом.';
export const website_assistants_roles_sales_features_f1 = (): string => 'Потребности и интерес — по вашим вопросам';
export const website_assistants_roles_sales_features_f2 = (): string => 'Ответы о продукте и работа с возражениями';
export const website_assistants_roles_sales_features_f3 = (): string => 'Интерес клиента и следующий шаг для менеджера';
export const website_assistants_roles_sales_metadescription = (): string =>
	'аллоя отвечает на вопросы о вашем продукте, уточняет потребности и собирает заявки по телефону. Менеджер получает итог разговора и детали обращения.';
export const website_assistants_roles_sales_metatitle = (): string => 'ИИ-ассистент для продаж по телефону';
export const website_assistants_roles_sales_name = (): string => 'Продажи';
export const website_assistants_roles_sales_tagline = (): string => 'Пока менеджер занят, разговор не стоит на месте.';
export const website_assistants_roles_satisfaction_aboutdescription = (): string =>
	'«Всё нормально» не всегда значит, что клиент доволен. аллоя задаёт ваши вопросы, уточняет ответы и сохраняет обратную связь. Вы видите оценку вместе с тем, что за ней стоит.';
export const website_assistants_roles_satisfaction_abouttitle = (): string => 'Не только оценка. Причина.';
export const website_assistants_roles_satisfaction_features_f1 = (): string =>
	'NPS и CSAT-опросы, которые звучат как настоящие разговоры';
export const website_assistants_roles_satisfaction_features_f2 = (): string =>
	'Сбор открытой обратной связи с анализом настроения';
export const website_assistants_roles_satisfaction_features_f3 = (): string => 'Причины недовольства словами клиента';
export const website_assistants_roles_satisfaction_metadescription = (): string =>
	'аллоя звонит клиентам после покупки или визита, задаёт ваши вопросы и собирает обратную связь. Оценки и причины недовольства — в результатах звонка.';
export const website_assistants_roles_satisfaction_metatitle = (): string => 'Опрос клиентов по телефону с ИИ';
export const website_assistants_roles_satisfaction_name = (): string => 'Удовлетворённость';
export const website_assistants_roles_satisfaction_tagline = (): string => 'Не гадайте, доволен ли клиент. Спросите.';
export const website_assistants_roles_support_aboutdescription = (): string =>
	'аллоя отвечает по вашим документам и помогает разобраться шаг за шагом. Сложный случай — переводит на вашего сотрудника. Вопросы и ответы остаются в истории звонка, а не в памяти дежурного.';
export const website_assistants_roles_support_abouttitle = (): string => 'Первая линия поддержки, которая не спит.';
export const website_assistants_roles_support_features_f1 = (): string =>
	'Ответы из вашей базы знаний в реальном времени';
export const website_assistants_roles_support_features_f2 = (): string =>
	'Пошаговое устранение неполадок вместе со звонящим';
export const website_assistants_roles_support_features_f3 = (): string =>
	'Перевод сложных обращений на вашего сотрудника';
export const website_assistants_roles_support_metadescription = (): string =>
	'аллоя отвечает на вопросы клиентов по вашей базе знаний, помогает разобраться с типичными проблемами и переводит сложные обращения на человека.';
export const website_assistants_roles_support_metatitle = (): string => 'ИИ-ассистент поддержки по телефону';
export const website_assistants_roles_support_name = (): string => 'Поддержка';
export const website_assistants_roles_support_tagline = (): string => 'Клиенту нужен ответ, а не «позвоните завтра».';
export const website_contacts_form_consent_error = (): string =>
	'Подтвердите согласие на обработку персональных данных';
export const website_contacts_form_consent_link = (): string => 'обработку персональных данных';
export const website_contacts_form_consent_prefix = (): string => 'Я соглашаюсь на';
export const website_contacts_form_email_label = (): string => 'Электронная почта';
export const website_contacts_form_email_placeholder = (): string => 'you@company.ru';
export const website_contacts_form_error = (params: { email: string }): string =>
	`Не удалось отправить сообщение. Попробуйте позже или напишите нам на ${params.email}.`;
export const website_contacts_form_message_label = (): string => 'Сообщение';
export const website_contacts_form_message_placeholder = (): string => 'Расскажите, чем мы можем помочь...';
export const website_contacts_form_name_label = (): string => 'Имя';
export const website_contacts_form_name_placeholder = (): string => 'Как вас зовут?';
export const website_contacts_form_sending = (): string => 'Отправляем…';
export const website_contacts_form_submit = (): string => 'Отправить';
export const website_contacts_form_success = (): string => 'Спасибо! Мы свяжемся с вами в ближайшее время.';
export const website_contacts_info_title = (): string => 'Контактная информация';
export const website_contacts_legal_title = (): string => 'Реквизиты';
export const website_contacts_telegram_ceo_label = (): string => 'Написать CEO';
export const website_contacts_telegram_cto_label = (): string => 'Написать CTO';
export const website_contacts_meta_description = (): string =>
	'Свяжитесь с командой аллоя. Электронная почта, адрес и форма обратной связи.';
export const website_contacts_meta_title = (): string => 'Контакты · аллоя';
export const website_contacts_subtitle = (): string => 'Вопросы, предложения, сотрудничество — напишите нам.';
export const website_contacts_hero_title = (): string => 'Мы на связи.';
export const website_cookienotice_accept = (): string => 'Хорошо';
export const website_cookienotice_aria = (): string => 'Уведомление об использовании файлов cookie';
export const website_cookienotice_link = (): string => 'cookie';
export const website_cookienotice_text = (): string => 'Пользуясь сайтом, вы соглашаетесь с использованием файлов';
export const website_cta_primary = (): string => 'Узнать цены';
export const website_cta_subtitle = (): string =>
	'Выберите роль. Через пять минут — первый пробный разговор. 60 минут бесплатно, без карты.';
export const website_cta_title = (): string => 'Наймите первого ИИ-сотрудника.';
export const website_differentiators_listening_description = (): string =>
	'Слушайте разговор вживую. Нужно поправить ответ? Шепните подсказку ассистенту — клиент её не услышит.';
export const website_differentiators_listening_stat = (): string => 'Прямой';
export const website_differentiators_listening_statlabel = (): string => 'эфир';
export const website_differentiators_listening_title = (): string => 'Слушайте и вмешивайтесь.';
export const website_differentiators_teams_description = (): string =>
	'Продажи, поддержка, запись — каждый занимается своим. Ассистенты передают друг другу разговор вместе с его историей.';
export const website_differentiators_teams_stat = (): string => 'Командная';
export const website_differentiators_teams_statlabel = (): string => 'работа';
export const website_differentiators_teams_title = (): string => 'Один звонок. Несколько специалистов.';
export const website_differentiators_selfimprove_description = (): string =>
	'ИИ-ассистент сам разбирает ошибки и уточняет инструкции. Без заявок инженерам — с историей изменений.';
export const website_differentiators_selfimprove_stat = (): string => 'Автономное';
export const website_differentiators_selfimprove_statlabel = (): string => 'обучение';
export const website_differentiators_selfimprove_title = (): string => 'Учится на своих ошибках.';
export const website_differentiators_sentiment_description = (): string =>
	'Настроение, расшифровка и итог — рядом. Не нужно слушать всё подряд, чтобы найти разговор, которому стоит уделить внимание.';
export const website_differentiators_sentiment_stat = (): string => 'Настроение';
export const website_differentiators_sentiment_statlabel = (): string => 'звонка';
export const website_differentiators_sentiment_title = (): string => 'Пульс каждого разговора.';
export const website_differentiators_subtitle = (): string => 'От первого «алло» до результата.';
export const website_differentiators_title = (): string => 'Не просто берёт трубку.';
export const website_footer_companycolumn = (): string => 'Компания';
export const website_footer_copyright = (): string => 'аллоя';
export const website_footer_madein = (): string => 'Сделано с душой.';
export const website_footer_partneragreement = (): string => 'Партнёрский договор';
export const website_footer_privacy = (): string => 'Конфиденциальность';
export const website_footer_productcolumn = (): string => 'Продукт';
export const website_footer_tagline = (): string => 'ИИ, который берёт трубку — чтобы вам не пришлось.';
export const website_footer_terms = (): string => 'Условия использования';
export const website_foundertelegram = (p: { name: string | number }): string => `${p.name} в Telegram`;
export const website_hero_badge = (): string => 'ИИ, который слышит';
export const website_hero_secondarycta = (): string => 'ИИ-сотрудники, которые берут трубку';
export const website_hero_subtitle = (): string => '*и не уходит на обед';
export const website_hero_titlehighlight = (): string => 'слушаю.»';
export const website_hero_titleline1 = (): string => '«Алло, я ';
export const website_legal_company_inn_label = (): string => 'ИНН';
export const website_legal_company_ogrnip_label = (): string => 'ОГРНИП';
export const website_lifecycle_configure_description = (): string =>
	'Выберите роль, настройте характер, поделитесь знаниями.';
export const website_lifecycle_configure_title = (): string => 'Нанимайте';
export const website_lifecycle_deploy_description = (): string => 'Назначьте номер, включите — реальные звонки пошли.';
export const website_lifecycle_deploy_title = (): string => 'Запускайте';
export const website_lifecycle_monitor_description = (): string =>
	'Звонки в реальном времени, расшифровки на лету, подсказки прямо в разговоре.';
export const website_lifecycle_monitor_title = (): string => 'Наблюдайте';
export const website_lifecycle_optimize_description = (): string =>
	'ИИ учится на ошибках: уточняет инструкции и учитывает этот опыт в следующих звонках.';
export const website_lifecycle_optimize_title = (): string => 'Улучшайте';
export const website_lifecycle_subtitle = (): string => 'От найма до первого звонка — за одно утро.';
export const website_lifecycle_title = (): string => 'Запуск до обеда.';
export const website_missedcalls_meta_title = (): string => 'Пропущенные звонки клиентов — ИИ отвечает 24/7 | аллоя';
export const website_missedcalls_meta_description = (): string =>
	'ИИ-ассистент для приёма звонков: отвечает по вашим документам и собирает заявки, пока вы заняты. Подключите переадресацию со своего номера. 60 минут бесплатно.';
export const website_missedcalls_hero_badge = (): string => 'Страховка от пропущенных звонков';
export const website_missedcalls_hero_title = (): string => 'Клиент звонит в 23:47. аллоя на связи.';
export const website_missedcalls_hero_subtitle = (): string =>
	'Вы заняты — ИИ-сотрудник на линии. Ответит на вопросы, соберёт заявку и сохранит суть разговора.';
export const website_missedcalls_hero_cta = (): string => 'Начать бесплатно';
export const website_missedcalls_hero_cta_secondary = (): string => 'Посмотреть тарифы';
export const website_missedcalls_steps_title = (): string => 'Заняты? Есть кому ответить.';
export const website_missedcalls_steps_subtitle = (): string =>
	'Отвечайте как раньше. С переадресацией аллоя подхватит звонки, которые остались без ответа.';
export const website_missedcalls_step1_title = (): string => 'Подключите переадресацию';
export const website_missedcalls_step1_description = (): string =>
	'Выберите, когда подключать ассистента: если занято, нет ответа или телефон недоступен. Короткие коды для вашего оператора — в инструкции.';
export const website_missedcalls_step2_title = (): string => 'Загрузите цены и правила';
export const website_missedcalls_step2_description = (): string =>
	'Ассистент отвечает по вашей базе знаний — услуги, цены, адрес, условия. Без жёстких сценариев и «нажмите один».';
export const website_missedcalls_step3_title = (): string => 'Получайте суть разговора';
export const website_missedcalls_step3_description = (): string =>
	'Подключите уведомления на почту или в Telegram. После звонка получите краткий итог, а в кабинете найдёте полную расшифровку.';
export const website_missedcalls_trust_transfer = (): string => 'Переводит на живого сотрудника';
export const website_missedcalls_trust_number = (): string => 'Ваш номер остаётся у вас';
export const website_missedcalls_trust_law = (): string => '152-ФЗ, серверы в России';
export const website_missedcalls_trust_trial = (): string => '60 минут бесплатно, без карты';
export const website_missedcalls_cta_title = (): string => 'Перестаньте терять клиентов.';
export const website_missedcalls_cta_subtitle = (): string =>
	'Начните с пробного разговора. 60 минут бесплатно, без карты.';
export const website_meta_homedescription = (): string =>
	'Голосовые ИИ-ассистенты для бизнеса: запись клиентов, пропущенные звонки 24/7, автообзвон. 152-ФЗ, хостинг в России. Попробуйте бесплатно.';
export const website_meta_hometitle = (): string => 'аллоя · ИИ-сотрудники, которые берут трубку.';
export const website_nav_about = (): string => 'О нас';
export const website_nav_api = (): string => 'API';
export const website_nav_assistants = (): string => 'Ассистенты';
export const website_nav_contacts = (): string => 'Контакты';
export const website_nav_continue = (): string => 'Продолжить настройку';
export const website_nav_dashboard = (): string => 'Кабинет';
export const website_nav_home = (): string => 'Главная';
export const website_nav_login = (): string => 'Войти';
export const website_nav_partners = (): string => 'Партнёрам';
export const website_nav_platform = (): string => 'Платформа';
export const website_nav_pricing = (): string => 'Цены';
export const website_nav_solutions = (): string => 'Решения';
export const website_nav_technology = (): string => 'Технологии';
export const website_platform_analytics_description = (): string =>
	'Расшифровка, настроение и итог — на одной странице. Если включена запись, нажмите на реплику и послушайте этот момент. Без поиска на слух.';
export const website_platform_analytics_feature1 = (): string => 'Как менялось настроение клиента';
export const website_platform_analytics_feature2 = (): string => 'От реплики — к нужному моменту записи';
export const website_platform_analytics_feature3 = (): string => 'Итог, длительность и стоимость звонка';
export const website_platform_analytics_imagealt = (): string =>
	'Детальный просмотр звонка с полной расшифровкой и анализом настроения';
export const website_platform_analytics_label = (): string => 'Детализация';
export const website_platform_analytics_title = (): string => 'Что сказали. Чем закончилось.';
export const website_platform_campaigns_description = (): string =>
	'Вы задаёте цель и список контактов. аллоя напомнит о визите, уточнит оплату или соберёт обратную связь. Результат каждого разговора — в кабинете.';
export const website_platform_campaigns_feature1 = (): string => 'Загрузите контакты одним списком';
export const website_platform_campaigns_feature2 = (): string => 'Запустите обзвон сейчас или по расписанию';
export const website_platform_campaigns_feature3 = (): string => 'Посмотрите, чем закончился каждый звонок';
export const website_platform_campaigns_imagealt = (): string =>
	'Интерфейс управления кампаниями со списками контактов и расписанием';
export const website_platform_calls_label = (): string => 'Звонки';
export const website_platform_calls_title = (): string => 'Помните слова, а не номер?';
export const website_platform_calls_description = (): string =>
	'Ищите по словам клиента — «доставка завтра», «хочу вернуть», «спасибо». аллоя найдёт разговор и нужную реплику. История и расходы на звонок — рядом.';
export const website_platform_calls_feature1 = (): string =>
	'Поиск по словам внутри расшифровок, а не только по номеру';
export const website_platform_calls_feature2 = (): string => 'Фильтры по направлению, статусу и настроению';
export const website_platform_calls_feature3 = (): string => 'Выгрузка в CSV — для отчётности и разбора';
export const website_platform_calls_imagealt = (): string =>
	'Страница звонков: история с поиском, фильтрами, длительностью и стоимостью каждого звонка';
export const website_platform_campaigns_label = (): string => 'Кампании';
export const website_platform_campaigns_title = (): string => 'Звонки по списку — без рутины.';
export const website_platform_teams_label = (): string => 'Команды';
export const website_platform_teams_title = (): string => 'Не один ассистент. Команда.';
export const website_platform_teams_description = (): string =>
	'Первая линия встречает клиента. Продажи знают условия. Поддержка разбирается в деталях. Соберите их в команду — разговор и его история переходят к нужному специалисту.';
export const website_platform_teams_feature1 = (): string => 'Передача звонка нужному специалисту';
export const website_platform_teams_feature2 = (): string => 'Контекст разговора сохраняется при каждой передаче';
export const website_platform_teams_feature3 = (): string =>
	'Роли под задачи: первая линия, продажи, качество, возвраты';
export const website_platform_teams_imagealt = (): string =>
	'Страница команд: группы ассистентов с передачей звонка друг другу';
export const website_platform_dashboard_description = (): string =>
	'Звонки, расходы и остаток минут — на одном экране. Видно, какие звонки завершились, а какие закончились ошибкой. Детали разговора — в его истории.';
export const website_platform_dashboard_feature1 = (): string => 'Звонки, доля завершённых и остаток минут';
export const website_platform_dashboard_feature2 = (): string => 'Графики объёма звонков и настроений';
export const website_platform_dashboard_feature3 = (): string => 'Лента последних звонков';
export const website_platform_dashboard_imagealt = (): string =>
	'Обзор панели управления с ключевыми показателями звонков и графиками активности';
export const website_platform_dashboard_label = (): string => 'Сводка';
export const website_platform_dashboard_title = (): string => 'Что на линии. Что на счёте.';
export const website_platform_faq_subtitle = (): string => 'Возможности, настройка и юридические детали.';
export const website_platform_faq_title = (): string => 'Вопросы о платформе.';
export const website_platform_hero_subtitle = (): string =>
	'ИИ-ассистенты отвечают, звонят и передают разговор нужному специалисту.';
export const website_platform_hero_title = (): string => 'Одна платформа. Целый отдел.';
export const website_platform_knowledge_description = (): string =>
	'Добавьте цены, условия и ответы на частые вопросы. ИИ-ассистент находит нужное в ваших документах и объясняет клиенту — прямо в разговоре.';
export const website_platform_knowledge_feature1 = (): string => 'Документы вашего бизнеса';
export const website_platform_knowledge_feature2 = (): string => 'Цены и условия — из ваших документов';
export const website_platform_knowledge_feature3 = (): string => 'Ответы прямо во время разговора';
export const website_platform_knowledge_imagealt = (): string => 'Интерфейс загрузки и управления базой знаний';
export const website_platform_knowledge_label = (): string => 'База знаний';
export const website_platform_knowledge_title = (): string => 'Ваши документы. Его ответы.';
export const website_platform_meta_description = (): string =>
	'Создайте телефонную команду ИИ-ассистентов: база знаний, переводы между специалистами, подсказки в разговоре и история звонков. REST API и MCP.';
export const website_platform_meta_title = (): string => 'Платформа ИИ-агентов · аллоя';
export const website_platform_monitoring_description = (): string =>
	'Слушайте звонок и читайте расшифровку по ходу разговора. Нужно уточнить ответ? Шепните подсказку ассистенту — клиент её не услышит.';
export const website_platform_monitoring_feature1 = (): string => 'Расшифровка звонков в реальном времени';
export const website_platform_monitoring_feature2 = (): string => 'Подсказки ассистенту во время звонка';
export const website_platform_monitoring_feature3 = (): string => 'Прослушивание звонка в прямом эфире';
export const website_platform_monitoring_imagealt = (): string =>
	'Мониторинг звонков в реальном времени с расшифровкой';
export const website_platform_monitoring_label = (): string => 'Мониторинг';
export const website_platform_monitoring_title = (): string => 'Подскажите. Не прерывая звонок.';
export const website_platform_security_description = (): string =>
	'Разговоры и документы — на серверах в России. Вы выбираете, кому открыть доступ, какие системы подключить и когда удалить данные.';
export const website_platform_security_feature1 = (): string => 'Права доступа для команды и API-ключей';
export const website_platform_security_feature2 = (): string => 'Защищённое подключение к кабинету и API (TLS)';
export const website_platform_security_feature3 = (): string => 'Экспорт и удаление персональных данных';
export const website_platform_security_imagealt = (): string =>
	'Экран соответствия 152-ФЗ: экспорт и удаление персональных данных по номеру телефона';
export const website_platform_numbers_label = (): string => 'Номера';
export const website_platform_numbers_title = (): string => 'Свой номер или наш — на выбор.';
export const website_platform_numbers_description = (): string =>
	'Арендуйте номер в пару кликов или оставьте свой: настройте переадресацию коротким кодом либо подключите SIP-транк напрямую. Каждый номер закрепляется за своим ассистентом.';
export const website_platform_numbers_feature1 = (): string =>
	'Переадресация по коду — номер остаётся у вашего оператора';
export const website_platform_numbers_feature2 = (): string => 'Свой SIP-транк для тех, у кого уже есть телефония';
export const website_platform_numbers_feature3 = (): string => 'Номеров сколько угодно, у каждого — свой ассистент';
export const website_platform_numbers_imagealt = (): string =>
	'Страница номеров: подключённые номера с привязанными ассистентами';
export const website_platform_security_label = (): string => 'Безопасность';
export const website_platform_security_title = (): string => 'Ваши данные — под вашим контролем.';
export const website_platform_voiceagents_description = (): string =>
	'Продажи, поддержка, запись на приём — выберите готовую роль или создайте свою. Задайте голос, характер и правила, добавьте сведения о бизнесе. ИИ-сотрудник готов к пробному разговору.';
export const website_platform_voiceagents_feature1 = (): string => 'Естественные, человечные разговоры';
export const website_platform_voiceagents_feature2 = (): string => 'Ответы по вашим документам и ценам';
export const website_platform_voiceagents_feature3 = (): string => 'Настройка голоса и характера';
export const website_platform_voiceagents_imagealt = (): string =>
	'Список ассистентов с ролями, голосами и показателями по каждому';
export const website_platform_voiceagents_label = (): string => 'Голосовые ИИ-агенты';
export const website_platform_voiceagents_title = (): string => 'Специалист для каждой задачи.';
export const website_partners_alt_cta_apply = (): string => 'Подать заявку';
export const website_partners_alt_cta_dm = (): string => 'Написать в Telegram';
export const website_partners_alt_subtitle = (): string =>
	'Заявка занимает две минуты. Или просто напишите основателям.';
export const website_partners_alt_title = (): string => 'Начнём?';
export const website_partners_faq_attribution_a = (): string =>
	'Закрепление детерминированное — по зарегистрированной сделке или вашей реферальной ссылке, без cookie и сторонних трекеров. Оно действует 90 дней: в этом окне клиент закреплён за вами, и никто другой не получит по нему выплату. В спорных случаях приоритет у того, кто первым зарегистрировал сделку (п. 7 договора).';
export const website_partners_faq_attribution_q = (): string => 'А если клиент потом придёт через другого партнёра?';
export const website_partners_faq_churn_a = (): string =>
	'Доля выручки прекращается. Всё, что было выплачено до этого, остаётся вам — без откатов.';
export const website_partners_faq_churn_q = (): string => 'Что будет, если мой клиент уйдёт?';
export const website_partners_faq_ownership_a = (): string =>
	'Клиент ваш. Мы не делаем прямых перекрёстных продаж вашим клиентам в обход вас.';
export const website_partners_faq_ownership_q = (): string => 'Кому принадлежит клиент?';
export const website_partners_faq_payout_a = (): string =>
	'Ежемесячно. Расчёт около пяти рабочих дней после получения оплаты от клиента.';
export const website_partners_faq_payout_q = (): string => 'Когда выплачиваете?';
export const website_partners_faq_revshare_a = (): string =>
	'Процент от того, что мы фактически получили от вашего клиента за месяц. Не от подписки, не от прогноза — от поступившей оплаты.';
export const website_partners_faq_revshare_q = (): string => 'Как считаете долю выручки?';
export const website_partners_faq_subtitle = (): string => 'Если что-то не покрыли — напишите, ответим лично.';
export const website_partners_faq_title = (): string => 'Частые вопросы.';
export const website_partners_faq_whitelabel_a = (): string =>
	'На уровне «Стратег» обсуждаем индивидуальные форматы партнёрства, включая работу под общим брендом. Условия — по запросу основателям.';
export const website_partners_faq_whitelabel_q = (): string => 'Можно работать под своим брендом?';
export const website_partners_hero_subtitle = (): string => 'Доля с каждого платежа.';
export const website_partners_hero_title = (): string => 'Прямое партнёрство.';
export const website_partners_howitworks_step1_description = (): string =>
	'Двухминутная форма или сообщение в Telegram. Отвечают сами основатели — не бот.';
export const website_partners_howitworks_step1_title = (): string => 'Подаёте заявку';
export const website_partners_howitworks_step2_description = (): string =>
	'Регистрируете сделку. Оплату от клиента и поддержку мы берём на себя.';
export const website_partners_howitworks_step2_title = (): string => 'Закрываете сделки';
export const website_partners_howitworks_step3_description = (): string =>
	'Доля выручки приходит каждый месяц — после фактического поступления оплаты от клиента.';
export const website_partners_howitworks_step3_title = (): string => 'Получаете выплаты';
export const website_partners_howitworks_title = (): string => 'Как это работает.';
export const website_partners_jsonld_name = (p: { brand: string }): string => `Партнёрская программа ${p.brand}`;
export const website_partners_jsonld_desc_consultant = (p: { pct: number }): string =>
	`Пожизненная доля выручки ${p.pct}% от оплат привлечённых клиентов.`;
export const website_partners_jsonld_desc_strategist = (p: { pct: number; mrr: string }): string =>
	`Пожизненная доля выручки ${p.pct}% по индивидуальному соглашению либо при активной месячной выручке от ${p.mrr} ₽.`;
export const website_partners_jsonld_desc_integrator = (p: { pct: number; mrr: string }): string =>
	`Пожизненная доля выручки ${p.pct}% при активной месячной выручке от ${p.mrr} ₽.`;
export const website_partners_meta_description = (): string =>
	'Партнёрская программа аллоя: пожизненная доля выручки до 30%, прямой контакт с основателями, индивидуальные условия по соглашению. Без авансов и фондов.';
export const website_partners_meta_title = (): string => 'Партнёрам · аллоя';
export const website_partners_projector_arpu_label = (): string => 'Средний платёж';
export const website_partners_projector_clients_label = (): string => 'Активных клиентов';
export const website_partners_projector_footnote = (): string =>
	'Оценка при постоянных платежах и составе клиентов. Годовая сумма — без стартового бонуса. Выплаты — по фактическим поступлениям с учётом возвратов.';
export const website_partners_projector_locked_hint = (p: { amount: string }): string => `+${p.amount} до уровня`;
export const website_partners_projector_starter_bonus_hint = (p: { amount: string }): string =>
	`+${p.amount} за первые 90 дней`;
export const website_partners_projector_monthly_inflow = (): string => 'Совокупная месячная выручка';
export const website_partners_projector_per_month = (): string => 'в месяц';
export const website_partners_projector_per_year = (): string => 'в год';
export const website_partners_projector_subtitle = (): string => 'Двигайте ползунки. Считайте свою долю.';
export const website_partners_projector_title = (): string => 'Сколько вы заработаете.';
export const website_partners_track_integrator_name = (): string => 'Интегратор';
export const website_partners_track_integrator_perk1 = (): string => '30% в первые 90 дней';
export const website_partners_track_integrator_perk2 = (): string =>
	'Регистрация сделок и закрепление клиента на 90 дней';
export const website_partners_track_integrator_perk3 = (): string => 'Совместные истории внедрений';
export const website_partners_track_integrator_requirement = (): string => 'Активная выручка от 100 000 ₽/мес';
export const website_partners_track_consultant_name = (): string => 'Консультант';
export const website_partners_track_consultant_perk1 = (): string => '20% в первые 90 дней';
export const website_partners_track_consultant_perk2 = (): string => 'Партнёрская ссылка с отслеживанием переходов';
export const website_partners_track_consultant_perk3 = (): string => 'Связь с основателями в Telegram';
export const website_partners_track_consultant_requirement = (): string => 'Мгновенный доступ';
export const website_partners_track_share_lifetime = (): string => 'пожизненно';
export const website_partners_track_strategist_name = (): string => 'Стратег';
export const website_partners_track_strategist_perk1 = (): string => 'Приоритетная поддержка';
export const website_partners_track_strategist_perk2 = (): string => 'Индивидуальный пакет условий';
export const website_partners_track_strategist_perk3 = (): string => 'Совместное планирование развития продукта';
export const website_partners_track_strategist_requirement = (): string => 'Активная выручка от 1 000 000 ₽/мес';
export const website_pricing_alt_cta_platform = (): string => 'Смотреть платформу';
export const website_pricing_alt_cta_register = (): string => 'Начать бесплатно';
export const website_pricing_alt_subtitle = (): string =>
	'Проверьте ассистента на своих задачах. 60 минут бесплатно, без карты.';
export const website_pricing_alt_title = (): string => 'Сначала попробуйте.';
export const website_pricing_calc_ai_cost = (): string => 'С аллоя';
export const website_pricing_calc_avg_duration = (): string => 'Типичный звонок';
export const website_pricing_calc_calls_per_day = (): string => 'Звонков в день';
export const website_pricing_calc_employee_cost = (): string => 'Сотрудники';
export const website_pricing_calc_min_short = (): string => 'мин';
export const website_pricing_calc_monthly_volume = (): string => 'мин / мес';
export const website_pricing_calc_per_month = (): string => '/ мес';
export const website_pricing_calc_savings = (): string => 'Экономия';
export const website_pricing_calc_extra_cost = (): string => 'Дополнительные расходы';
export const website_pricing_examples_footer = (p: {
	days: number;
	hours: number;
	hourlyCost: string;
	callHours: number;
}): string =>
	`Сравниваем полные ставки: ${p.days} ${plural(p.days, { one: 'рабочий день', few: 'рабочих дня', many: 'рабочих дней', other: 'рабочего дня' })} по ${p.hours} ч, ${p.hourlyCost}/ч, до ${p.callHours} ч звонков на человека в день. Оценка не включает аренду номера и услуги вашего оператора.`;
export const website_pricing_examples_subtitle = (): string => 'Двигайте ползунки — увидите разницу.';
export const website_pricing_examples_title = (): string => 'Считайте под свои звонки.';
export const website_losscalc_title = (): string => 'Цена пропущенного звонка.';
export const website_losscalc_subtitle = (): string => 'Двигайте ползунки — увидите свои цифры.';
export const website_losscalc_missed_label = (): string => 'Необработанных звонков в месяц';
export const website_losscalc_check_label = (): string => 'Средний чек';
export const website_losscalc_loss_label = (): string => 'Возможная упущенная выручка';
export const website_losscalc_per_month = (): string => '₽ / мес';
export const website_losscalc_anchor_prefix = (): string => 'аллоя стоит';
export const website_losscalc_payback_lead = (): string => 'Тариф покроет выручка от';
export const website_losscalc_payback_unit = (p: { clients: number }): string =>
	`${plural(p.clients, {
		one: 'клиента',
		few: 'клиентов',
		many: 'клиентов',
		other: 'клиентов'
	})} в месяц`;
export const website_losscalc_footer = (p: { sharePct: number; lowerByPct: number }): string =>
	`Сценарий: ${p.sharePct}% необработанных звонков приводят к покупке, нижняя граница — на ${p.lowerByPct}% меньше. Это оценка выручки, не прибыли; не каждый звонок удастся вернуть.`;
export const website_pricing_faq_aidetection_a = (): string =>
	'Попробуйте демо и оцените сами. Это ИИ-ассистент: на прямой вопрос он честно объяснит, кто он. Если настроен перевод, клиент может попросить соединить его с человеком.';
export const website_pricing_faq_aidetection_q = (): string => 'Клиенты поймут, что разговаривают с ИИ?';
export const website_pricing_faq_calls_a = (): string =>
	`От ${formatPriceMajor(Math.min(...PRICING_TIERS.map((tier) => tier.overageRate)), 'RUB')} до ${formatPriceMajor(Math.max(...PRICING_TIERS.map((tier) => tier.overageRate)), 'RUB')}/мин сверх включённых, в зависимости от тарифа. Потребление видно в панели управления в любое время.`;
export const website_pricing_faq_calls_q = (): string => 'Сколько стоит звонок?';
export const website_pricing_faq_cancel_a = (): string =>
	'Да, в любой момент. Без штрафов, без скрытых условий. Неиспользованные минуты сохраняются до конца периода.';
export const website_pricing_faq_cancel_q = (): string => 'Можно ли отменить подписку?';
export const website_pricing_faq_integrations_a = (): string =>
	'Да. Через подключённый MCP-сервер ассистент работает с вашей системой прямо в разговоре. REST API запускает звонки, вебхуки передают результаты. Готовые коннекторы к популярным CRM — на подходе.';
export const website_pricing_faq_integrations_q = (): string => 'Можно ли интегрировать с моими инструментами?';
export const website_pricing_faq_legalentity_a = (): string =>
	'Да. Для безналичного расчёта поддерживаются ООО, ИП, АО и НКО. Укажите реквизиты в личном кабинете, выберите тариф и запросите счёт. Номер и статус счёта доступны там же. После полной оплаты счёта подписка активируется автоматически.';
export const website_pricing_faq_legalentity_q = (): string => 'У меня ООО или ИП — можно оплатить по счёту?';
export const website_pricing_faq_metering_a = (): string =>
	'Каждый тариф включает фиксированное число минут в месяц. Списание посекундное, чтобы вы не переплачивали за неполные минуты. Неиспользованные минуты не переносятся на следующий месяц. Превышение оплачивается по отдельной поминутной ставке — она указана на странице «Цены» и видна в панели управления в любой момент.';
export const website_pricing_faq_metering_q = (): string => 'Как учитываются минуты и что происходит при превышении?';
export const website_pricing_faq_mistakes_a = (): string =>
	'Подскажите ассистенту во время звонка или уточните его знания и инструкции после. Включите самообучение — ассистент будет разбирать ошибки и дополнять инструкции. Каждое изменение видно в истории и можно отменить.';
export const website_pricing_faq_mistakes_q = (): string => 'Что если ИИ ответит неправильно?';
export const website_pricing_faq_keepnumber_a = (): string =>
	'Нет, номер остаётся вашим и у вашего оператора — переносить его не нужно. Мы выдаём номер-приёмник, а вы один раз набираете код переадресации у оператора (работает у МТС, Билайн, МегаФон, t2 и Yota). Рекомендуем переадресацию «только неотвеченные»: сначала звонит ваш телефон, и ассистент подхватывает лишь те звонки, на которые никто не ответил. Отключить можно в любой момент таким же коротким кодом.';
export const website_pricing_faq_keepnumber_q = (): string => 'Нужно ли менять номер?';
export const website_pricing_faq_numbers_a = (): string =>
	'Нет — тариф покрывает работу ИИ и минуты разговора. Сам номер арендуется у оператора связи: стоимость зависит от региона и выбранного номера. Подключайте сколько угодно номеров — мы не ограничиваем их количество и не берём наценку за аренду.';
export const website_pricing_faq_numbers_q = (): string => 'Входит ли аренда телефонного номера в тариф?';
export const website_pricing_faq_paymentmethods_a = (): string =>
	'Доступны три способа. 1) Картой через CloudPayments — Visa, Mastercard, МИР, СБП, T‑Pay, SberPay или MIR Pay. Подходит для малого бизнеса, автосписания и чек 54-ФЗ приходят на почту. 2) Через СБП — мгновенная оплата по QR-коду из мобильного банка для бизнеса (Альфа‑Бизнес, СберБизнес, Точка Банк и другие): деньги поступают за секунды, реквизиты заполнять не нужно. 3) Безналичный расчёт через Точка Банк — для ООО, ИП и АО. Заполняете реквизиты в настройках, запрашиваете счёт, оплачиваете с расчётного счёта — подписка активируется автоматически после поступления средств.';
export const website_pricing_faq_numbersuspension_a = (): string =>
	'Если на балансе не хватит на месячную плату за номер, он переходит в статус «приостановлен» — звонки на него не принимаются, но номер закреплён за вашим аккаунтом 30 дней. После пополнения баланса он автоматически возвращается в работу — без обращения в поддержку. По истечении 30 дней без оплаты номер освобождается обратно к оператору. Своих SIP-номеров это не касается — там вы платите оператору напрямую.';
export const website_pricing_faq_numbersuspension_q = (): string =>
	'Что будет с номером, если на балансе закончатся деньги?';
export const website_pricing_faq_operatorlicense_a = (): string =>
	'Чтобы пользоваться аллоя, лицензия оператора связи не нужна: телефонию предоставляет МТС Exolve (АО «МТТ»), а со своим SIP-транком вы остаётесь у своего оператора. Но обязанности по персональным данным — отдельный вопрос: подключение сервиса не отменяет необходимые основания обработки, согласия клиентов и уведомление Роскомнадзора. Условия обработки данных указаны в документах на сайте.';
export const website_pricing_faq_operatorlicense_q = (): string =>
	'Нужна ли мне лицензия оператора связи или регистрация в Роскомнадзоре?';
export const website_pricing_faq_paymentmethods_q = (): string => 'Как можно оплатить подписку?';
export const website_pricing_faq_privacy_a = (): string =>
	'Российский сервис хранит и обрабатывает данные в России. В кабинете есть управление доступом, экспорт и удаление персональных данных; условия обработки опубликованы на сайте. Ваши обязанности перед клиентами сохраняются, а при подключении внешней системы нужно учитывать, какие данные вы ей передаёте.';
export const website_pricing_faq_privacy_q = (): string => 'Соответствует ли платформа 152-ФЗ?';
export const website_pricing_faq_scripts_a = (): string =>
	'Нет. Опишите задачу и правила работы, добавьте документы с услугами, ценами и ответами на частые вопросы. ИИ-ассистент опирается на них в разговоре — вам не нужно заранее придумывать каждую реплику.';
export const website_pricing_faq_scripts_q = (): string => 'Нужно ли мне писать сценарии?';
export const website_pricing_faq_setup_a = (): string =>
	'Первый пробный разговор — за пять минут: выберите роль, добавьте сведения о бизнесе и нажмите «Тестировать». Для реальных звонков подключите номер. Без программирования и ИТ-отдела.';
export const website_pricing_faq_setup_q = (): string => 'Сколько времени занимает настройка?';
export const website_pricing_faq_subtitle = (): string => 'Что у нас обычно спрашивают.';
export const website_pricing_faq_title = (): string => 'Вопросы? Отвечаем.';
export const website_pricing_faq_transfer_a = (): string =>
	'Укажите номер сотрудника и включите перевод. Если соединиться не получится, ассистент продолжит разговор. Итог сохранится в кабинете и придёт в подключённые уведомления.';
export const website_pricing_faq_transfer_q = (): string => 'А если клиент попросит позвать менеджера?';
export const website_pricing_faq_trial_a = (): string =>
	'После регистрации вы сразу получаете 60 бесплатных минут разговора — без карты и без ограничения по времени. Создавайте ассистентов, подключайте номера, тестируйте сценарии. Когда минуты закончатся, выберите тариф и продолжайте работать — все настройки сохраняются.';
export const website_pricing_faq_trial_q = (): string => 'Как работает бесплатный пробный период?';
export const website_pricing_hero_subtitle = (): string => '*без собеседований';
export const website_pricing_hero_title = (): string => 'Наймите ИИ‑сотрудника.';
export const website_pricing_howitworks_step1_description = (): string =>
	'Чем выше тариф — тем дешевле минуты сверх включённых в пакет.';
export const website_pricing_howitworks_step1_title = (): string => 'Выберите тариф';
export const website_pricing_howitworks_step2_description = (): string =>
	'Продажи, поддержка, запись на приём — выберите готовую роль или создайте свою.';
export const website_pricing_howitworks_step2_title = (): string => 'Выберите роль';
export const website_pricing_howitworks_step3_description = (): string =>
	'Подключите свой номер или арендуйте новый — звонки будет принимать аллоя.';
export const website_pricing_howitworks_step3_title = (): string => 'Назначьте номер';
export const website_pricing_howitworks_title = (): string => 'Просто как раз-два-три.';
export const website_pricing_included_analytics_description = (): string =>
	'Мониторинг в реальном времени, расшифровки, анализ настроения и резюме.';
export const website_pricing_included_analytics_stat = (): string => '24/7';
export const website_pricing_included_analytics_statlabel = (): string => 'мониторинг';
export const website_pricing_included_analytics_title = (): string => 'Аналитика';
export const website_pricing_included_api_description = (): string =>
	'Запускайте звонки и получайте результаты в своих системах — через REST API и вебхуки.';
export const website_pricing_included_api_stat = (): string => 'API';
export const website_pricing_included_api_statlabel = (): string => 'доступ';
export const website_pricing_included_api_title = (): string => 'Интеграции';
export const website_pricing_included_assistants_description = (): string =>
	'Создавайте столько ИИ-ассистентов, сколько нужно — для каждого отдела, филиала и задачи.';
export const website_pricing_included_assistants_stat = (): string => '∞';
export const website_pricing_included_assistants_statlabel = (): string => 'ассистентов';
export const website_pricing_included_assistants_title = (): string => 'Ассистенты';
export const website_pricing_included_knowledge_description = (): string =>
	'Цены, услуги и правила компании — в документах, по которым отвечает ассистент.';
export const website_pricing_included_knowledge_stat = (): string => 'Ваши';
export const website_pricing_included_knowledge_statlabel = (): string => 'знания';
export const website_pricing_included_knowledge_title = (): string => 'База знаний';
export const website_pricing_included_numbers_description = (): string =>
	'Подключайте свои номера или арендуйте новые. Аренда оплачивается отдельно.';
export const website_pricing_included_numbers_stat = (): string => '∞';
export const website_pricing_included_numbers_statlabel = (): string => 'номеров';
export const website_pricing_included_numbers_title = (): string => 'Номера';
export const website_pricing_included_security_description = (): string =>
	'Данные звонков — на серверах в России. Доступ, экспорт и удаление — под вашим контролем.';
export const website_pricing_included_security_stat = (): string => 'Россия';
export const website_pricing_included_security_statlabel = (): string => 'серверы';
export const website_pricing_included_security_title = (): string => '152-ФЗ и безопасность';
export const website_pricing_included_subtitle = (): string => 'На любом тарифе.';
export const website_pricing_included_title = (): string => 'Все возможности.';
export const website_pricing_meta_description = (): string =>
	'Сравните тарифы аллоя для звонков: включённые минуты и стоимость сверх пакета. Все возможности и неограниченное число ИИ-ассистентов — на любом тарифе.';
export const website_pricing_meta_title = (): string => 'Цены на ИИ-ассистента · аллоя';
export const website_pricing_rails_card_description = (): string =>
	'Оплата картой для физлиц, ИП и самозанятых. Данные карты хранятся на стороне CloudPayments — мы не храним.';
export const website_pricing_rails_card_feature_methods = (): string => 'МИР, Visa, Mastercard, SberPay, T-Pay';
export const website_pricing_rails_card_feature_receipt = (): string => 'Электронный чек 54-ФЗ';
export const website_pricing_rails_card_feature_refund = (): string => 'Возврат за 1–3 рабочих дня';
export const website_pricing_rails_card_title = (): string => 'Картой';
export const website_pricing_rails_subtitle = (): string =>
	'Выберите подходящий — тариф и включённые минуты одинаковы.';
export const website_pricing_rails_title = (): string => 'Три способа оплаты.';
export const website_pricing_rails_wire_description = (): string =>
	'Счёт в Точка Банк для ООО, ИП, АО и НКО. Подписка активируется после поступления средств на расчётный счёт.';
export const website_pricing_rails_wire_feature_accounting = (): string => 'Акт и счёт-фактура для бухгалтерии';
export const website_pricing_rails_wire_feature_forms = (): string => 'Для ООО, ИП, АО и НКО';
export const website_pricing_rails_wire_feature_manual = (): string => 'Активация по факту поступления';
export const website_pricing_rails_wire_title = (): string => 'Безналичный расчёт';
export const website_pricing_rails_sbp_title = (): string => 'СБП';
export const website_pricing_rails_sbp_description = (): string =>
	'Мгновенная оплата по QR-коду из мобильного приложения вашего банка для бизнеса. Деньги поступают за секунды.';
export const website_pricing_rails_sbp_feature_instant = (): string => 'Активация за считанные секунды';
export const website_pricing_rails_sbp_feature_no_inn = (): string => 'Не нужно заполнять реквизиты';
export const website_pricing_rails_sbp_feature_banks = (): string => 'Альфа‑Бизнес, СберБизнес, Точка Банк и другие';
export const website_pricing_tier_cta = (): string => 'Начать бесплатно';
export const website_pricing_tier_feature_all = (): string => 'Все возможности';
export const website_pricing_tier_included = (): string => 'минут включено';
export const website_pricing_tier_oasis_desc = (): string => 'От 50 звонков в день';
export const website_pricing_tier_oasis_name = (): string => 'Оазис';
export const website_pricing_tier_overage = (): string => '/ мин сверх включённых';
export const website_pricing_tier_per_month = (): string => '/ мес';
export const website_pricing_tier_sprout_desc = (): string => 'До 10 звонков в день';
export const website_pricing_tier_sprout_name = (): string => 'Росток';
export const website_pricing_tier_tree_desc = (): string => 'Около 20 звонков в день';
export const website_pricing_tier_tree_name = (): string => 'Дерево';
export const website_sections_aboutthisrole = (): string => 'Об этой роли';
export const website_sections_getstarted = (): string => 'Начать';
export const website_sections_hero = (): string => 'Главный блок';
export const website_sections_keydifferentiators = (): string => 'Ключевые преимущества';
export const website_sections_relatedroles = (): string => 'Похожие роли';
export const website_sections_trustsignals = (): string => 'Сигналы доверия';
export const website_sections_trythisrole = (): string => 'Попробовать эту роль';
export const website_sections_verticalcrosssell = (): string => 'Другие отрасли';
export const website_sections_verticalhero = (): string => 'Отраслевое решение';
export const website_sections_verticalroles = (): string => 'Подходящие ассистенты';
export const website_sections_verticalstats = (): string => 'Статистика отрасли';
export const website_sections_verticaltrust = (): string => 'Безопасность и соответствие';
export const website_sections_verticalusecases = (): string => 'Сценарии использования';
export const website_technology_alloya_f1 = (): string => 'Определяет, когда собеседник закончил фразу';
export const website_technology_alloya_f2 = (): string => 'Управляет паузами и перебиваниями';
export const website_technology_alloya_f3 = (): string => 'Сопоставляет услышанную речь со своим ответом';
export const website_technology_alloya_f4 = (): string => 'Подготавливает звук телефонной линии к распознаванию';
export const website_technology_alloya_f5 = (): string => 'Управляет восстановлением после сбоев связи';
export const website_technology_alloya_f6 = (): string => 'Решает, когда завершить звонок или позвать человека';
export const website_technology_alloya_f7 = (): string => 'Передаёт модели сведения из ваших документов';
export const website_technology_alloya_label = (): string => 'Движок аллоя';
export const website_technology_alloya_title = (): string => 'Ведёт разговор';
export const website_technology_benchmark_subtitle = (): string =>
	'Улица, кафе, метро. Перебивания, поправки и чужие разговоры. Проверяем не удачную реплику, а весь звонок.';
export const website_technology_benchmark_title = (): string => 'Не только в тишине.';
export const website_technology_calls = (p: { count: number }): string =>
	`${p.count} ${plural(p.count, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' })}`;
export const website_technology_cta_subtitle = (): string =>
	'Оставьте номер на главной, и ассистент позвонит. Задайте вопрос, уточните детали — оцените разговор сами.';
export const website_technology_cta_title = (): string => 'Услышьте сами.';
export const website_technology_hero_subtitle = (): string =>
	'Яндекс распознаёт речь, формулирует ответ и произносит его. Когда ассистенту говорить, а когда слушать, решает аллоя.';
export const website_technology_hero_title = (): string => 'Нейросети Яндекса. Разговор ведёт аллоя.';
export const website_technology_meta_description = (): string =>
	'Как устроен голосовой ИИ-ассистент аллоя: нейросети Яндекса, управление разговором и проверки на звонках. Результаты тестов в шуме, задержки и ограничения.';
export const website_technology_meta_title = (): string => 'Технологии голосового ИИ-ассистента · аллоя';
export const website_technology_method_title = (): string => 'Как проверяли';
export const website_technology_method_sample_title = (): string => 'Что проверяли';
export const website_technology_method_sample = (p: { perCondition: string }): string =>
	`16 вопросов о салоне, шесть синтезированных голосов в двух темпах и записи шума. ${p.perCondition} на условие — выбранные сочетания, не все возможные.`;
export const website_technology_method_line_title = (): string => 'Как звонили';
export const website_technology_method_line = (): string =>
	'Распознавание, генерация ответа и синтез речи. Локальный SIP-стенд, звук 8 кГц. Не сеть мобильного оператора.';
export const website_technology_method_scoring_title = (): string => 'Как оценивали';
export const website_technology_method_scoring = (p: { calls: number; unknown: number }): string =>
	`Все ${p.calls} звонков проведены один раз, без замены неудачных попыток. Оценка автоматическая. В таблице учитываем полноту и достоверность ответов, в общем итоге — ещё задержку и ход разговора. Когда звонящий молчит, ожидаем тишину.${p.unknown ? ` В ${p.unknown} звонках оценка ответов неполная.` : ''}`;
export const website_technology_method_scope_title = (): string => 'Чего замер не доказывает';
export const website_technology_method_scope = (): string =>
	'Полнота ответа не означает отсутствие повторов. Качество перебиваний этим замером не подтверждено; естественность голоса не оценивали.';
export const website_technology_outof = (p: { hits: number; total: number }): string => `${p.hits} из ${p.total}`;
export const website_technology_row_cafe = (): string => 'Кафе: шум и разговор за соседним столиком';
export const website_technology_row_cafesilent = (): string => 'Кафе: звонящий молчит, рядом громко говорят';
export const website_technology_row_clean = (): string => 'Тишина';
export const website_technology_row_metro = (): string => 'Метро, шум на 5 дБ тише голоса';
export const website_technology_row_street0 = (): string => 'Улица, шум громкостью с голос';
export const website_technology_row_street10 = (): string => 'Улица, шум на 10 дБ тише голоса';
export const website_technology_row_street5 = (): string => 'Улица, шум на 5 дБ тише голоса';
export const website_technology_row_metro10 = (): string => 'Метро, шум на 10 дБ тише голоса';
export const website_technology_row_metro0 = (): string => 'Метро, шум громкостью с голос';
export const website_technology_row_cafe10 = (): string => 'Кафе, шум на 10 дБ тише голоса';
export const website_technology_row_cafe5 = (): string => 'Кафе, шум на 5 дБ тише голоса';
export const website_technology_row_cafe0 = (): string => 'Кафе, шум громкостью с голос';
export const website_technology_row_echo = (): string => 'Эхо ответа в линии';
export const website_technology_row_followup = (): string => 'Второй вопрос и прощание';
export const website_technology_row_correction = (): string => 'Поправка после ответа';
export const website_technology_row_correction_street = (): string => 'Поправка на улице, шум на 5 дБ тише';
export const website_technology_row_correction_quiet = (): string => 'Поправка, голос ослаблен на 12 дБ';
export const website_technology_row_hold = (): string => 'Просьба подождать и вопрос через 10 секунд';
export const website_technology_row_talkover = (): string => 'Вопрос во время приветствия';
export const website_technology_split_subtitle = (): string =>
	'Нейросети умеют слушать и говорить. Разговаривать по телефону их учит аллоя.';
export const website_technology_split_title = (): string => 'Кто что делает.';
export const website_technology_stat_bystander_label = (): string => 'Чужая речь';
export const website_technology_stat_bystander_detail = (): string =>
	'Звонков с нежелательным ответом, когда сам звонящий молчал';
export const website_technology_stat_grounded_label = (): string => 'Ответы по делу';
export const website_technology_stat_grounded_detail = (): string => 'Звонков, где все ответы прошли проверку';
export const website_technology_stat_timing_label = (): string => 'Ожидание ответа';
export const website_technology_stat_timing_detail = (): string => 'Медиана для полных и достоверных ответов';
export const website_technology_stat_source = (p: { date: string }): string => `Тестовый стенд · ${p.date}`;
export const website_technology_timing_coverage = (p: {
	observed: string;
	missing: number;
	unassessed: number;
}): string =>
	`Время рассчитано для ${p.observed} вопросов — только по полным и достоверным ответам. ${p.unassessed ? `Без оценки остались ${p.unassessed}, без зачтённого ответа — ${p.missing - p.unassessed}.` : `Все вопросы оценены; без зачтённого ответа — ${p.missing}.`}`;
export const website_technology_timing_onset = (): string => 'Начало содержательного ответа';
export const website_technology_timing_completion = (): string => 'Завершение ответной фразы';
export const website_technology_timing_values = (p: { median: string; p90: string }): string =>
	`Медиана ${p.median} · p90 ${p.p90}`;
export const website_technology_timing_clock = (): string =>
	'От конца вопроса до приёма аудио на стенде, по распознанным словам. Не до первого звука и не до воспроизведения на телефоне. Завершение — конец необходимой ответной фразы, а не всей реплики. p90: 90% измерений укладываются в это время.';
export const website_technology_results_note = (): string =>
	'Даже в зачтённых звонках встречались повторы. Ещё исправляем долгие паузы, пропущенные ответы и реакцию на чужую речь.';
export const website_technology_results_total = (p: { passed: string }): string =>
	`Автоматическая оценка: ${p.passed} звонков зачтены`;
export const website_technology_results_failed = (p: { failed: number }): string =>
	`Не получили зачёт: ${website_technology_calls({ count: p.failed })}. Учитываем ответы, задержку и ход разговора.`;
export const website_technology_table_caption = (): string =>
	'Время — медиана для полных и достоверных ответов с замером. Прочерк — нет измерения.';
export const website_technology_table_col_outcome = (): string => 'Зачтено звонков';
export const website_technology_table_col_timing = (): string => 'Вопросы с замером';
export const website_technology_table_col_condition = (): string => 'Условие';
export const website_technology_table_col_onset = (): string => 'До ответа';
export const website_technology_table_title = (): string => 'Результаты по условиям';
export const website_technology_testing_live_description = (): string =>
	'Это замер выше: записи голоса и шума, настоящие речевые сервисы. Локальный SIP-стенд — не сеть мобильного оператора.';
export const website_technology_testing_live_title = (): string => 'Разговоры в шуме';
export const website_technology_testing_paired_description = (): string =>
	'Новое поведение сравниваем со старым на одних и тех же вопросах и одинаковом шуме, а не на удачных примерах.';
export const website_technology_testing_paired_title = (): string => 'Сравнение на одинаковых звонках';
export const website_technology_testing_redfirst_description = (): string =>
	'Каждую найденную ошибку сначала воспроизводим тестом и только потом чиним — так она не вернётся незаметно.';
export const website_technology_testing_redfirst_title = (): string => 'Сначала тест, потом исправление';
export const website_technology_testing_simulated_description = (): string =>
	'Тысячи последовательностей пауз, перебиваний и сбоев — без речевых сервисов. Проверяют логику, в число звонков выше не входят.';
export const website_technology_testing_simulated_title = (): string => 'Программные симуляции';
export const website_technology_testing_subtitle = (): string =>
	'Ошибку в разговоре дешевле поймать до звонка вашего клиента.';
export const website_technology_testing_title = (): string => 'Как мы проверяем.';
export const website_technology_yandex_f1 = (): string => 'Распознавание русской речи';
export const website_technology_yandex_f2 = (): string => 'Языковая модель, которая формулирует ответ';
export const website_technology_yandex_f3 = (): string => 'Синтез естественного голоса';
export const website_technology_yandex_f4 = (): string => 'Поиск по вашим документам';
export const website_technology_yandex_label = (): string => 'Нейросети Яндекса';
export const website_technology_yandex_title = (): string => 'Слышат и говорят';
export const website_testcall_callended = (): string => 'Звонок завершён';
export const website_testcall_consent = (): string =>
	'Позвонит через пару секунд — спрашивайте о чём угодно. Один звонок, без спама';
export const website_testcall_dialog_title = (): string => 'Демо-звонок';
export const website_testcall_didntring = (): string => 'Не позвонили? Попробуйте ещё раз';
export const website_testcall_errortitle = (): string => 'Не удалось подключиться';
export const website_testcall_livelabel = (): string => 'На связи';
export const website_testcall_connectionlost = (): string => 'Связь потеряна';
export const website_testcall_unavailable = (): string => 'Демо-звонок временно недоступен';
export const website_testcall_you = (): string => 'Вы';
export const website_testcall_assistant = (): string => 'аллоя';
export const website_testcall_human = (): string => 'Человек';
export const website_testcall_empty = (): string => 'Расшифровка появится здесь';
export const website_testcall_emptyended = (): string => 'В этом звонке нет расшифровки';
export const website_testcall_connectionhint = (): string =>
	'Связь с расшифровкой потеряна. Сам звонок может продолжаться';
export const website_testcall_phonelabel = (): string => 'Номер телефона';
export const website_testcall_submit = (): string => 'Хочу услышать';
export const website_testcall_nolivetranscript = (): string => 'Не удалось загрузить расшифровку';
export const website_testcall_success = (): string => 'Звоним вам';
export const website_testcall_successsubtext = (): string => 'Когда зазвонит телефон, возьмите трубку';
export const website_testcall_tryagain = (): string => 'Попробовать снова';
export const website_trust_152fz = (): string => 'Соответствует 152-ФЗ';
export const website_trust_zerosetup = (): string => '0 ₽ за внедрение';
export const website_trust_yandexai = (): string => 'Нейросети Яндекса';
export const website_trust_ruhosted = (): string => 'Хостинг в России';
export const website_verticals_avtosalony_cta_subtitle = (): string =>
	'Поручите ассистенту первые вопросы о машинах и условиях покупки. 60 минут бесплатно, без карты.';
export const website_verticals_avtosalony_cta_title = (): string => 'Больше времени на клиента в зале.';
export const website_verticals_avtosalony_hero_badge = (): string => 'Для автосалонов';
export const website_verticals_avtosalony_hero_subtitle = (): string =>
	'ИИ-ассистент расскажет о моделях и условиях покупки, уточнит запрос и сохранит итог разговора.';
export const website_verticals_avtosalony_hero_title = (): string => 'Пока вы показываете машину — кто берёт трубку?';
export const website_verticals_avtosalony_meta_description = (): string =>
	'ИИ-телефонный ассистент для автосалонов: берёт каждый звонок, квалифицирует клиента, присылает карточку в Telegram. Перезваниваете раньше конкурента.';
export const website_verticals_avtosalony_meta_title = (): string => 'ИИ-телефонный ассистент для автосалонов · аллоя';
export const website_verticals_avtosalony_nav_label = (): string => 'Автосалоны';
export const website_verticals_avtosalony_nav_tagline = (): string => 'Модели, цены и заявки.';
export const website_verticals_avtosalony_roles_title = (): string => 'Ассистенты, созданные для вашего автосалона.';
export const website_verticals_avtosalony_stats_s1 = (): string => '16%';
export const website_verticals_avtosalony_stats_s1label = (): string =>
	'прямых звонков в автобизнесе остаются без ответа';
export const website_verticals_avtosalony_stats_s2 = (): string => '63%';
export const website_verticals_avtosalony_stats_s2label = (): string =>
	'заявок на обратный звонок в автобизнесе остаются без ответа';
export const website_verticals_avtosalony_stats_s3 = (): string => '3 496 ₽';
export const website_verticals_avtosalony_stats_s3label = (): string =>
	'средняя стоимость одной заявки в автобизнесе, июнь 2025 года';
export const website_verticals_avtosalony_stats_source = (): string =>
	'Callibri: 581 449 обращений от 255 компаний автосегмента — салонов, дилеров, сервисов и магазинов запчастей — за июнь 2024 — июнь 2025; отдельной разбивки по дилерским центрам нет. Доля неотвеченных считается по звонкам, отслеженным коллтрекингом, стоимость заявки — за январь — июнь 2025.';
export const website_verticals_avtosalony_usecases_title = (): string => 'Что аллоя берёт на себя в вашем автосалоне.';
export const website_verticals_avtosalony_usecases_uc1_description = (): string =>
	'Клиент звонит узнать цену или наличие — ИИ выясняет бюджет, потребность в кредите или трейд-ин и передаёт горячего клиента в отдел продаж.';
export const website_verticals_avtosalony_usecases_uc1_f1 = (): string => 'Выяснение бюджета и предпочтений по модели';
export const website_verticals_avtosalony_usecases_uc1_f2 = (): string =>
	'Уточнение потребности в кредитовании и трейд-ин';
export const website_verticals_avtosalony_usecases_uc1_f3 = (): string =>
	'Перезваниваете раньше, чем он наберёт соседний салон';
export const website_verticals_avtosalony_usecases_uc1_label = (): string => 'Квалификация клиентов';
export const website_verticals_avtosalony_usecases_uc1_title = (): string =>
	'Квалифицируйте покупателей — с первого звонка.';
export const website_verticals_avtosalony_usecases_uc2_description = (): string =>
	'Потенциальный покупатель звонит записаться на тест-драйв — ИИ подбирает удобное время, фиксирует предпочтения и подтверждает запись.';
export const website_verticals_avtosalony_usecases_uc2_f1 = (): string =>
	'Подбор даты и времени с учётом графика салона';
export const website_verticals_avtosalony_usecases_uc2_f2 = (): string =>
	'Фиксация модели, комплектации и контактных данных';
export const website_verticals_avtosalony_usecases_uc2_f3 = (): string => 'Приезжают на встречу, а не переносят';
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
export const website_verticals_avtosalony_usecases_uc4_f3 = (): string => 'Клиент ждёт вашу поставку, а не уходит';
export const website_verticals_avtosalony_usecases_uc4_label = (): string => 'Наличие на складе';
export const website_verticals_avtosalony_usecases_uc4_title = (): string =>
	'Отвечайте о наличии — без ожидания на линии.';
export const website_verticals_avtoservisy_cta_subtitle = (): string =>
	'Проверьте, как ассистент отвечает на вопросы о вашем сервисе. 60 минут бесплатно, без карты.';
export const website_verticals_avtoservisy_cta_title = (): string => 'Мастерам — машины. аллоя — звонки.';
export const website_verticals_avtoservisy_hero_badge = (): string => 'Для независимых автосервисов и СТО';
export const website_verticals_avtoservisy_hero_subtitle = (): string =>
	'Клиент хочет узнать цену или оставить заявку на ремонт. ИИ-ассистент отвечает по вашим условиям, пока мастер занят машиной.';
export const website_verticals_avtoservisy_hero_title = (): string => 'У ваших мастеров руки в масле — не на телефоне.';
export const website_verticals_avtoservisy_meta_description = (): string =>
	'ИИ-телефонный ассистент для автосервисов: запись на ТО и ремонт, уведомления о готовности авто, напоминания о сервисе. Соответствует 152-ФЗ.';
export const website_verticals_avtoservisy_meta_title = (): string =>
	'ИИ-телефонный ассистент для автосервисов и СТО · аллоя';
export const website_verticals_avtoservisy_nav_label = (): string => 'Автосервисы';
export const website_verticals_avtoservisy_nav_tagline = (): string => 'Цены и заявки на ремонт.';
export const website_verticals_avtoservisy_roles_title = (): string => 'Ассистенты, созданные для вашего автосервиса.';
export const website_verticals_avtoservisy_stats_s1 = (): string => '16%';
export const website_verticals_avtoservisy_stats_s1label = (): string =>
	'прямых звонков в автобизнесе остаются без ответа';
export const website_verticals_avtoservisy_stats_s2 = (): string => '130,2 тыс.';
export const website_verticals_avtoservisy_stats_s2label = (): string =>
	'точек автосервиса работало в России на конец 2025 года';
export const website_verticals_avtoservisy_stats_s3 = (): string => '1,2 трлн ₽';
export const website_verticals_avtoservisy_stats_s3label = (): string =>
	'ёмкость рынка автосервиса в России в 2025 году';
export const website_verticals_avtoservisy_stats_source = (): string =>
	'Callibri: автосегмент целиком, включая сервисы, — 581 449 обращений от 255 компаний за июнь 2024 — июнь 2025. АВТОСТАТ: точки обслуживания легковых автомобилей и ёмкость сервисных услуг для них по 69 регионам, только стоимость работ, без запчастей.';
export const website_verticals_avtoservisy_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем автосервисе.';
export const website_verticals_avtoservisy_usecases_uc1_description = (): string =>
	'Клиент звонит по поводу замены масла, диагностики или кузовного ремонта — ИИ-ассистент уточняет марку автомобиля, вид работ и записывает на свободное время.';
export const website_verticals_avtoservisy_usecases_uc1_f1 = (): string =>
	'Проверка свободных слотов и запись на удобное время';
export const website_verticals_avtoservisy_usecases_uc1_f2 = (): string =>
	'Сбор данных об автомобиле: марка, модель, год, пробег';
export const website_verticals_avtoservisy_usecases_uc1_f3 = (): string => 'Клиент знает, куда и когда ехать';
export const website_verticals_avtoservisy_usecases_uc1_label = (): string => 'Запись на ремонт';
export const website_verticals_avtoservisy_usecases_uc1_title = (): string =>
	'Записывайте на ТО и ремонт — круглосуточно.';
export const website_verticals_avtoservisy_usecases_uc2_description = (): string =>
	'Когда ремонт завершён, ИИ автоматически звонит владельцу и сообщает, что автомобиль готов к выдаче. Мастерам больше не нужно отвлекаться на обзвон.';
export const website_verticals_avtoservisy_usecases_uc2_f1 = (): string =>
	'Автоматический исходящий звонок при завершении ремонта';
export const website_verticals_avtoservisy_usecases_uc2_f2 = (): string =>
	'Информирование о стоимости выполненных работ';
export const website_verticals_avtoservisy_usecases_uc2_f3 = (): string => 'Готовые машины забирают в тот же день';
export const website_verticals_avtoservisy_usecases_uc2_label = (): string => 'Уведомления о готовности';
export const website_verticals_avtoservisy_usecases_uc2_title = (): string =>
	'Сообщайте о готовности автомобиля — без отвлечения мастеров.';
export const website_verticals_avtoservisy_usecases_uc3_description = (): string =>
	'Стоимость замены масла, наличие запчастей, статус ремонта — ассистент отвечает на самые частые вопросы без участия мастера-приёмщика.';
export const website_verticals_avtoservisy_usecases_uc3_f1 = (): string =>
	'Ориентировочные цены на типовые услуги и работы';
export const website_verticals_avtoservisy_usecases_uc3_f2 = (): string => 'Статус текущего ремонта и сроки готовности';
export const website_verticals_avtoservisy_usecases_uc3_f3 = (): string =>
	'Мастера не отвлекаются на справочные вопросы';
export const website_verticals_avtoservisy_usecases_uc3_label = (): string => 'Частые вопросы';
export const website_verticals_avtoservisy_usecases_uc3_title = (): string =>
	'Отвечайте на типовые вопросы — мгновенно.';
export const website_verticals_avtoservisy_usecases_uc4_description = (): string =>
	'ИИ звонит клиентам, когда подходит срок замены масла, прохождения техосмотра или сезонной смены шин. Вы получаете возвратных клиентов без ручной работы.';
export const website_verticals_avtoservisy_usecases_uc4_f1 = (): string =>
	'Автоматические звонки по пробегу или календарю обслуживания';
export const website_verticals_avtoservisy_usecases_uc4_f2 = (): string =>
	'Напоминание о сезонном шиномонтаже и техосмотре';
export const website_verticals_avtoservisy_usecases_uc4_f3 = (): string => 'Сервис загружен ещё до конца разговора';
export const website_verticals_avtoservisy_usecases_uc4_label = (): string => 'Напоминания о сервисе';
export const website_verticals_avtoservisy_usecases_uc4_title = (): string =>
	'Напоминайте о плановом ТО — автоматически.';
export const website_verticals_byuti_cta_subtitle = (): string =>
	'Проверьте ассистента на вопросах об услугах и ценах. 60 минут бесплатно, без карты.';
export const website_verticals_byuti_cta_title = (): string => 'Клиенту в кресле — ваше внимание.';
export const website_verticals_byuti_hero_badge = (): string => 'Для салонов красоты и СПА';
export const website_verticals_byuti_hero_subtitle = (): string =>
	'Стрижку не поставить на паузу. ИИ-ассистент расскажет об услугах, назовёт ваши цены и соберёт заявку.';
export const website_verticals_byuti_hero_title = (): string => 'Пока вы стрижёте — клиентам отвечает аллоя.';
export const website_verticals_byuti_meta_description = (): string =>
	'Виртуальный администратор для салона красоты: ИИ-ассистент принимает записи 24/7, напоминает о визите и отвечает на вопросы. Соответствует 152-ФЗ.';
export const website_verticals_byuti_meta_title = (): string =>
	'ИИ-телефонный ассистент для салонов красоты и СПА · аллоя';
export const website_verticals_byuti_nav_label = (): string => 'Красота';
export const website_verticals_byuti_nav_tagline = (): string => 'Услуги, цены и заявки.';
export const website_verticals_byuti_roles_title = (): string => 'Ассистенты, созданные для вашего салона.';
export const website_verticals_byuti_stats_s1 = (): string => '16,8%';
export const website_verticals_byuti_stats_s1label = (): string =>
	'звонков теряют компании сферы услуг — от ремонта до бьюти';
export const website_verticals_byuti_stats_s2 = (): string => '321,5 млрд ₽';
export const website_verticals_byuti_stats_s2label = (): string =>
	'оборот парикмахерских и косметологических услуг России за 2025 год';
export const website_verticals_byuti_stats_s3 = (): string => '109 тыс.';
export const website_verticals_byuti_stats_s3label = (): string =>
	'парикмахерских и салонов красоты работало в России в 2024 году';
export const website_verticals_byuti_stats_source = (): string =>
	'Callibri: 712 000 обращений в компании сферы услуг — ремонт, перевозки, фитнес, туризм, бьюти — за июнь 2024 — июнь 2025; отдельной разбивки по бьюти в исследовании нет. Росстат: оборот парикмахерских и косметологических услуг за 2025 год. BusinesStat: парикмахерские и салоны красоты вместе, данные за 2024 год.';
export const website_verticals_byuti_usecases_title = (): string => 'Что аллоя берёт на себя в вашем салоне.';
export const website_verticals_byuti_usecases_uc1_description = (): string =>
	'Клиент звонит, ИИ-ассистент подбирает удобное время и оформляет запись — без ожидания на линии, без участия администратора.';
export const website_verticals_byuti_usecases_uc1_f1 = (): string => 'Подбор мастера по специализации и доступности';
export const website_verticals_byuti_usecases_uc1_f2 = (): string => 'Подтверждение записи прямо по телефону';
export const website_verticals_byuti_usecases_uc1_f3 = (): string => 'Заявка в Telegram, пока вы у кресла';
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
	'Цены, услуги, часы работы, как добраться — виртуальный администратор отвечает на частые вопросы, не отвлекая мастеров.';
export const website_verticals_byuti_usecases_uc3_f1 = (): string => 'Прайс-лист, описание процедур и акции';
export const website_verticals_byuti_usecases_uc3_f2 = (): string => 'Часы работы, адрес и схема проезда';
export const website_verticals_byuti_usecases_uc3_f3 = (): string =>
	'Администратор подключается только к сложным случаям';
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
	'Проверьте ассистента на вопросах о доставке, оплате и возврате. 60 минут бесплатно, без карты.';
export const website_verticals_internetmagaziny_cta_title = (): string => 'Заказами занимаетесь вы. Звонками — аллоя.';
export const website_verticals_internetmagaziny_hero_badge = (): string => 'Для интернет-магазинов';
export const website_verticals_internetmagaziny_hero_subtitle = (): string =>
	'Доставка, оплата, возврат — покупателю нужен ответ сейчас. аллоя объясняет ваши условия, пока команда собирает заказы.';
export const website_verticals_internetmagaziny_hero_title = (): string =>
	'Ваши клиенты не хотят ждать на линии — они хотят знать, где их заказ.';
export const website_verticals_internetmagaziny_meta_description = (): string =>
	'ИИ-телефонный ассистент для интернет-магазинов: статус заказа, подтверждение, возвраты и допродажи — круглосуточно. Резюме звонка в Telegram, серверы в России.';
export const website_verticals_internetmagaziny_meta_title = (): string =>
	'ИИ-телефонный ассистент для интернет-магазинов · аллоя';
export const website_verticals_internetmagaziny_nav_label = (): string => 'Интернет-магазины';
export const website_verticals_internetmagaziny_nav_tagline = (): string => 'Доставка, оплата, возврат.';
export const website_verticals_internetmagaziny_roles_title = (): string =>
	'Ассистенты, созданные для вашего интернет-магазина.';
export const website_verticals_internetmagaziny_stats_s1 = (): string => '26%';
export const website_verticals_internetmagaziny_stats_s1label = (): string =>
	'звонков в региональные интернет-магазины остаются без ответа';
export const website_verticals_internetmagaziny_stats_s2 = (): string => '11,5 трлн ₽';
export const website_verticals_internetmagaziny_stats_s2label = (): string =>
	'объём интернет-торговли в России за 2025 год';
export const website_verticals_internetmagaziny_stats_s3 = (): string => '+39,8%';
export const website_verticals_internetmagaziny_stats_s3label = (): string =>
	'рост стоимости конверсии в e-commerce, I квартал 2026 года';
export const website_verticals_internetmagaziny_stats_source = (): string =>
	'Callibri: 315 000 обращений по 105 региональным интернет-магазинам — без Ozon и Wildberries — за июнь 2024 — июнь 2025. АКИТ: рынок за 2025 год по методологии ассоциации. E-Promo: более 104 тыс. рекламных кампаний, I квартал 2026 к I кварталу 2025, сегмент e-commerce.';
export const website_verticals_internetmagaziny_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем интернет-магазине.';
export const website_verticals_internetmagaziny_usecases_uc1_description = (): string =>
	'Покупатели звонят, ИИ-ассистент находит заказ по номеру или телефону, сообщает статус и трек-номер — без ожидания на линии.';
export const website_verticals_internetmagaziny_usecases_uc1_f1 = (): string =>
	'Поиск заказа по номеру, телефону или ФИО клиента';
export const website_verticals_internetmagaziny_usecases_uc1_f2 = (): string =>
	'Сообщение статуса доставки и трек-номера в реальном времени';
export const website_verticals_internetmagaziny_usecases_uc1_f3 = (): string =>
	'Линия свободна для действительно сложных обращений';
export const website_verticals_internetmagaziny_usecases_uc1_label = (): string => 'Статус заказа';
export const website_verticals_internetmagaziny_usecases_uc1_title = (): string =>
	'Отвечайте на «Где мой заказ?» — мгновенно.';
export const website_verticals_internetmagaziny_usecases_uc2_description = (): string =>
	'ИИ-ассистент обзванивает покупателей для подтверждения заказа, уточняет адрес и время доставки — сокращая процент отказов.';
export const website_verticals_internetmagaziny_usecases_uc2_f1 = (): string =>
	'Исходящий обзвон для подтверждения новых заказов';
export const website_verticals_internetmagaziny_usecases_uc2_f2 = (): string =>
	'Уточнение адреса, времени доставки и способа оплаты';
export const website_verticals_internetmagaziny_usecases_uc2_f3 = (): string => 'Резюме каждого разговора в Telegram';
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
	'Покупатель не пишет в поддержку второй раз';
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
	'Менеджер звонит тем, кто уже заинтересован';
export const website_verticals_internetmagaziny_usecases_uc4_label = (): string => 'Допродажи';
export const website_verticals_internetmagaziny_usecases_uc4_title = (): string =>
	'Увеличивайте средний чек — с каждым звонком.';
export const website_verticals_kliniki_cta_subtitle = (): string =>
	'Начните с вопросов об услугах, ценах и подготовке к приёму. 60 минут бесплатно, без карты.';
export const website_verticals_kliniki_cta_title = (): string => 'Пациенту — ваше внимание.';
export const website_verticals_kliniki_hero_badge = (): string => 'Для клиник и стоматологий';
export const website_verticals_kliniki_hero_subtitle = (): string =>
	'Сколько стоит приём, как подготовиться, куда приехать? ИИ-ассистент отвечает по вашим документам и собирает заявки.';
export const website_verticals_kliniki_hero_title = (): string =>
	'Администратор занят пациентом. На звонок ответит аллоя.';
export const website_verticals_kliniki_meta_description = (): string =>
	'ИИ-ассистент для клиники и стоматологии: круглосуточно отвечает пациентам, рассказывает о приёме по вашей базе знаний и передаёт итог звонка администратору.';
export const website_verticals_kliniki_meta_title = (): string =>
	'ИИ-телефонный ассистент для клиник и стоматологий · аллоя';
export const website_verticals_kliniki_nav_label = (): string => 'Медицина';
export const website_verticals_kliniki_nav_tagline = (): string => 'Услуги и подготовка к приёму.';
export const website_verticals_kliniki_roles_title = (): string => 'Ассистенты, созданные для вашей клиники.';
export const website_verticals_kliniki_stats_s1 = (): string => '20%';
export const website_verticals_kliniki_stats_s1label = (): string =>
	'звонков в клинику остаются без ответа — операторская служба не справляется с пиковыми нагрузками';
export const website_verticals_kliniki_stats_s2 = (): string => '28,5 мин';
export const website_verticals_kliniki_stats_s2label = (): string =>
	'среднее время до ответного звонка по заявке — пациент ждёт 5–10 минут';
export const website_verticals_kliniki_stats_s3 = (): string => '33 из 100';
export const website_verticals_kliniki_stats_s3label = (): string =>
	'стоматологий не перезвонили по заявке с сайта ни разу';
export const website_verticals_kliniki_stats_source = (): string =>
	'Callibri: 605 медицинских компаний, свыше 1,15 млн обращений за июнь 2024 — июнь 2025. OneLink: тайный покупатель, 100 несетевых стоматологий в 10 городах, 2026 год. Это выборки авторов исследований, а не рынок целиком.';
export const website_verticals_kliniki_usecases_title = (): string => 'Что аллоя берёт на себя на телефоне клиники.';
export const website_verticals_kliniki_usecases_uc1_description = (): string =>
	'Пациент звонит, когда администратор занят другим пациентом или клиника уже закрыта. аллоя отвечает голосом, выясняет вопрос и передаёт обращение администратору.';
export const website_verticals_kliniki_usecases_uc1_f1 = (): string => 'Ответ с первой секунды, без ожидания на линии';
export const website_verticals_kliniki_usecases_uc1_f2 = (): string => 'Ночью, в выходные и в пиковые часы — все сразу';
export const website_verticals_kliniki_usecases_uc1_f3 = (): string =>
	'Перевод на администратора, когда пациент просит человека';
export const website_verticals_kliniki_usecases_uc1_label = (): string => 'Приём звонков';
export const website_verticals_kliniki_usecases_uc1_title = (): string => 'Отвечайте на каждый звонок — круглосуточно.';
export const website_verticals_kliniki_usecases_uc2_description = (): string =>
	'Часы работы, адрес, подготовка к процедуре, стоимость услуг — ассистент находит ответы в базе знаний клиники.';
export const website_verticals_kliniki_usecases_uc2_f1 = (): string => 'Расписание приёма, адрес и схема проезда';
export const website_verticals_kliniki_usecases_uc2_f2 = (): string =>
	'Подготовка к анализам и процедурам — из ваших документов';
export const website_verticals_kliniki_usecases_uc2_f3 = (): string =>
	'Чего нет в базе — честно скажет, а не придумает';
export const website_verticals_kliniki_usecases_uc2_label = (): string => 'Вопросы пациентов';
export const website_verticals_kliniki_usecases_uc2_title = (): string => 'Отвечайте на частые вопросы — мгновенно.';
export const website_verticals_kliniki_usecases_uc3_description = (): string =>
	'Пациент просит перезвонить — ассистент уточняет удобное время и номер, и система сама ставит звонок в расписание. Напоминания о визите — обзвоном по вашему списку.';
export const website_verticals_kliniki_usecases_uc3_f1 = (): string => 'Перезвон в согласованное с пациентом время';
export const website_verticals_kliniki_usecases_uc3_f2 = (): string =>
	'Обзвон с напоминанием о визите по вашему списку';
export const website_verticals_kliniki_usecases_uc3_f3 = (): string =>
	'«Больше не звоните» — номер исключается из обзвона сразу';
export const website_verticals_kliniki_usecases_uc3_label = (): string => 'Перезвон и напоминания';
export const website_verticals_kliniki_usecases_uc3_title = (): string =>
	'Перезванивайте пациентам, не держа это в голове.';
export const website_verticals_kliniki_usecases_uc4_description = (): string =>
	'После разговора администратор видит расшифровку, краткий итог и то, о чём просил пациент — в кабинете и на почте, а событие можно забрать вебхуком.';
export const website_verticals_kliniki_usecases_uc4_f1 = (): string => 'Расшифровка и запись разговора';
export const website_verticals_kliniki_usecases_uc4_f2 = (): string =>
	'Краткий итог: с чем звонил пациент и о чём договорились';
export const website_verticals_kliniki_usecases_uc4_f3 = (): string =>
	'Уведомление на почту, в Telegram или вебхуком к вам';
export const website_verticals_kliniki_usecases_uc4_label = (): string => 'Итог звонка';
export const website_verticals_kliniki_usecases_uc4_title = (): string => 'Получайте итог каждого звонка.';
export const website_verticals_nedvizhimost_cta_subtitle = (): string =>
	'Проверьте, как ассистент рассказывает об объектах и выясняет запрос покупателя. 60 минут бесплатно, без карты.';
export const website_verticals_nedvizhimost_cta_title = (): string => 'Пока вы на показе — аллоя на линии.';
export const website_verticals_nedvizhimost_hero_badge = (): string => 'Для застройщиков и агентств недвижимости';
export const website_verticals_nedvizhimost_hero_subtitle = (): string =>
	'Покупатель спрашивает о районе, бюджете и сроках. аллоя отвечает по вашим объектам и собирает детали — даже когда агент на показе.';
export const website_verticals_nedvizhimost_hero_title = (): string =>
	'Не теряйте клиентов — квалифицируйте их с первого звонка.';
export const website_verticals_nedvizhimost_meta_description = (): string =>
	'ИИ-телефонный ассистент для застройщиков и агентств недвижимости: квалифицирует покупателя, отвечает по объектам и записывает на просмотр.';
export const website_verticals_nedvizhimost_meta_title = (): string =>
	'ИИ-ассистент для застройщиков и агентств недвижимости · аллоя';
export const website_verticals_nedvizhimost_nav_label = (): string => 'Недвижимость';
export const website_verticals_nedvizhimost_nav_tagline = (): string => 'Объекты и запрос покупателя.';
export const website_verticals_nedvizhimost_roles_title = (): string =>
	'Ассистенты, созданные для вашего отдела продаж.';
export const website_verticals_nedvizhimost_stats_s1 = (): string => '82,5%';
export const website_verticals_nedvizhimost_stats_s1label = (): string =>
	'звонков в отделы продаж недвижимости остались без ответа — 50 534 из 61 229';
export const website_verticals_nedvizhimost_stats_s2 = (): string => '58%';
export const website_verticals_nedvizhimost_stats_s2label = (): string =>
	'заявок на обратный звонок застройщики так и не обработали';
export const website_verticals_nedvizhimost_stats_s3 = (): string => 'почти втрое';
export const website_verticals_nedvizhimost_stats_s3label = (): string =>
	'выросла стоимость заявки у застройщиков с января по июнь 2025 года';
export const website_verticals_nedvizhimost_stats_source = (): string =>
	'Callibri: 166 753 обращения по 234 компаниям — застройщики и арендодатели, без крупных федеральных игроков — за июнь 2024 — июнь 2025. Доля неотвеченных считается по 61 229 звонкам, отслеженным коллтрекингом; стоимость заявки — за январь — июнь 2025.';
export const website_verticals_nedvizhimost_usecases_title = (): string =>
	'Что аллоя берёт на себя в вашем отделе продаж.';
export const website_verticals_nedvizhimost_usecases_uc1_description = (): string =>
	'ИИ-ассистент принимает звонок, выясняет бюджет, готовность к ипотеке и предпочтения по району — и присылает готовую карточку в Telegram, пока покупатель ещё смотрит объекты.';
export const website_verticals_nedvizhimost_usecases_uc1_f1 = (): string =>
	'Выяснение бюджета и источника финансирования';
export const website_verticals_nedvizhimost_usecases_uc1_f2 = (): string =>
	'Определение предпочтений по району и типу жилья';
export const website_verticals_nedvizhimost_usecases_uc1_f3 = (): string => 'Карточка клиента, пока он ещё выбирает';
export const website_verticals_nedvizhimost_usecases_uc1_label = (): string => 'Квалификация клиентов';
export const website_verticals_nedvizhimost_usecases_uc1_title = (): string =>
	'Квалифицируйте каждый звонок — автоматически.';
export const website_verticals_nedvizhimost_usecases_uc2_description = (): string =>
	'Наличие квартир, планировки, цены за квадратный метр, условия ипотеки — ассистент мгновенно отвечает на вопросы по вашим объектам.';
export const website_verticals_nedvizhimost_usecases_uc2_f1 = (): string =>
	'Информация о наличии квартир и свободных планировках';
export const website_verticals_nedvizhimost_usecases_uc2_f2 = (): string => 'Актуальные цены и условия рассрочки';
export const website_verticals_nedvizhimost_usecases_uc2_f3 = (): string =>
	'Покупатель узнаёт всё, не дожидаясь менеджера';
export const website_verticals_nedvizhimost_usecases_uc2_label = (): string => 'Вопросы по объектам';
export const website_verticals_nedvizhimost_usecases_uc2_title = (): string =>
	'Отвечайте на вопросы по объектам — без ожидания на линии.';
export const website_verticals_nedvizhimost_usecases_uc3_description = (): string =>
	'Клиент хочет посмотреть квартиру — ассистент подбирает удобное время, записывает на просмотр и отправляет подтверждение.';
export const website_verticals_nedvizhimost_usecases_uc3_f1 = (): string => 'Подбор удобного времени для визита';
export const website_verticals_nedvizhimost_usecases_uc3_f2 = (): string =>
	'Запись на просмотр с учётом графика менеджера';
export const website_verticals_nedvizhimost_usecases_uc3_f3 = (): string => 'Просмотры не срываются в последний момент';
export const website_verticals_nedvizhimost_usecases_uc3_label = (): string => 'Запись на просмотр';
export const website_verticals_nedvizhimost_usecases_uc3_title = (): string =>
	'Записывайте на просмотры — круглосуточно.';
export const website_verticals_nedvizhimost_usecases_uc4_description = (): string =>
	'После первого контакта ассистент перезванивает клиенту, уточняет интерес, напоминает об акциях и продвигает сделку по воронке.';
export const website_verticals_nedvizhimost_usecases_uc4_f1 = (): string =>
	'Автоматические повторные звонки по расписанию';
export const website_verticals_nedvizhimost_usecases_uc4_f2 = (): string =>
	'Информирование об акциях и спецпредложениях';
export const website_verticals_nedvizhimost_usecases_uc4_f3 = (): string => 'Резюме и настроение каждого разговора';
export const website_verticals_nedvizhimost_usecases_uc4_label = (): string => 'Дожим и повторные звонки';
export const website_verticals_nedvizhimost_usecases_uc4_title = (): string =>
	'Продвигайте сделки — не упуская ни одного клиента.';
export const website_verticals_obrazovanie_cta_subtitle = (): string =>
	'Дайте ассистенту программу курса — и задайте вопросы будущего ученика. 60 минут бесплатно, без карты.';
export const website_verticals_obrazovanie_cta_title = (): string => 'Поручите аллоя первые разговоры о курсе.';
export const website_verticals_obrazovanie_hero_badge = (): string => 'Для онлайн-школ и инфобизнеса';
export const website_verticals_obrazovanie_hero_subtitle = (): string =>
	'Подойдёт ли курс, когда начало, как оплатить? аллоя отвечает по вашим программам и выясняет запрос, пока менеджер занят другим учеником.';
export const website_verticals_obrazovanie_hero_title = (): string =>
	'Менеджер разговаривает. Следующая заявка уже пришла.';
export const website_verticals_obrazovanie_meta_description = (): string =>
	'Голосовой ИИ-ассистент для онлайн-образования: квалификация, напоминания о вебинарах и честная обратная связь от студентов. Резюме каждого звонка — в Telegram.';
export const website_verticals_obrazovanie_meta_title = (): string =>
	'ИИ-телефонный ассистент для онлайн-школ и инфобизнеса · аллоя';
export const website_verticals_obrazovanie_nav_label = (): string => 'Образование';
export const website_verticals_obrazovanie_nav_tagline = (): string => 'Курсы и условия обучения.';
export const website_verticals_obrazovanie_roles_title = (): string => 'Ассистенты, созданные для онлайн-образования.';
export const website_verticals_obrazovanie_stats_s1 = (): string => '154 млрд ₽';
export const website_verticals_obrazovanie_stats_s1label = (): string => 'выручка российского edtech-рынка за 2025 год';
export const website_verticals_obrazovanie_stats_s2 = (): string => '8,1 млн';
export const website_verticals_obrazovanie_stats_s2label = (): string => 'человек в России учатся онлайн';
export const website_verticals_obrazovanie_stats_s3 = (): string => '58%';
export const website_verticals_obrazovanie_stats_s3label = (): string =>
	'опрошенных планируют учиться в ближайшие 12 месяцев';
export const website_verticals_obrazovanie_stats_source = (): string =>
	'Smart Ranking: выручка edtech-компаний за 2025 год по собственному сбору агентства. Минобрнауки: студенты и слушатели программ повышения квалификации в онлайн-формате. «Нетология»: онлайн-опрос 2 500 взрослых, август 2025.';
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
export const website_verticals_obrazovanie_usecases_uc2_f3 = (): string => 'Меньше пропусков на старте вебинара';
export const website_verticals_obrazovanie_usecases_uc2_label = (): string => 'Напоминания о вебинарах';
export const website_verticals_obrazovanie_usecases_uc2_title = (): string =>
	'Заполняйте вебинарные комнаты — без пропусков.';
export const website_verticals_obrazovanie_usecases_uc3_description = (): string =>
	'После оплаты ассистент звонит новому студенту, помогает разобраться с платформой, напоминает о расписании первых занятий и отвечает на организационные вопросы.';
export const website_verticals_obrazovanie_usecases_uc3_f1 = (): string =>
	'Приветственный звонок с инструкцией по входу на платформу';
export const website_verticals_obrazovanie_usecases_uc3_f2 = (): string =>
	'Напоминание о расписании первых уроков и сроках';
export const website_verticals_obrazovanie_usecases_uc3_f3 = (): string => 'Первая неделя проходит без потока вопросов';
export const website_verticals_obrazovanie_usecases_uc3_label = (): string => 'Зачисление и адаптация';
export const website_verticals_obrazovanie_usecases_uc3_title = (): string => 'Сопровождайте студентов с первого дня.';
export const website_verticals_obrazovanie_usecases_uc4_description = (): string =>
	'ИИ-ассистент проводит телефонные опросы после завершения модуля или курса, собирает оценку NPS и фиксирует конкретные замечания для улучшения продукта.';
export const website_verticals_obrazovanie_usecases_uc4_f1 = (): string =>
	'Автоматический обзвон по завершении модуля или курса';
export const website_verticals_obrazovanie_usecases_uc4_f2 = (): string => 'Сбор оценки NPS и развёрнутых комментариев';
export const website_verticals_obrazovanie_usecases_uc4_f3 = (): string => 'Что студенты думают на самом деле';
export const website_verticals_obrazovanie_usecases_uc4_label = (): string => 'Обратная связь и NPS';
export const website_verticals_obrazovanie_usecases_uc4_title = (): string =>
	'Узнавайте мнение студентов — в масштабе.';
export const website_verticals_oteli_cta_subtitle = (): string =>
	'Проверьте ассистента на вопросах, которые гости задают каждый день. 60 минут бесплатно, без карты.';
export const website_verticals_oteli_cta_title = (): string => 'Гостю у стойки — ваше внимание.';
export const website_verticals_oteli_hero_badge = (): string => 'Для отелей и курортов';
export const website_verticals_oteli_hero_subtitle = (): string =>
	'Во сколько заезд, можно ли с собакой, есть ли парковка? аллоя объяснит ваши правила, пока ресепшн оформляет гостей.';
export const website_verticals_oteli_hero_title = (): string => 'Гости заселяются. Телефон не ждёт.';
export const website_verticals_oteli_meta_description = (): string =>
	'ИИ-телефонный ассистент для отелей и курортов: принимает брони круглосуточно, отвечает гостям и присылает заявку в Telegram. Ночной звонок не теряется.';
export const website_verticals_oteli_meta_title = (): string => 'ИИ-телефонный ассистент для отелей и курортов · аллоя';
export const website_verticals_oteli_nav_label = (): string => 'Отели';
export const website_verticals_oteli_nav_tagline = (): string => 'Заезд, номера, правила.';
export const website_verticals_oteli_roles_title = (): string => 'Ассистенты, созданные для вашего отеля.';
export const website_verticals_oteli_stats_s1 = (): string => 'до 51,2%';
export const website_verticals_oteli_stats_s1label = (): string =>
	'клиентов не дозванивались до компаний в индустрии туризма в пиковый месяц';
export const website_verticals_oteli_stats_s2 = (): string => '66%';
export const website_verticals_oteli_stats_s2label = (): string =>
	'бронирований гости оформили напрямую: сайт, соцсети, телефон';
export const website_verticals_oteli_stats_s3 = (): string => '91%';
export const website_verticals_oteli_stats_s3label = (): string =>
	'отельеров столкнулись с дефицитом персонала в 2025 году';
export const website_verticals_oteli_stats_source = (): string =>
	'Calltouch: более 150 сайтов и почти 6 млн обращений в индустрии туризма, пик — июль 2022; отели отдельно не выделены. Институт Гайдара: опрос 2 000 туристов и 600 отельеров по итогам 2025 года. Ventra Go! и «Островок»: онлайн-опрос более 150 отельеров, июль 2025.';
export const website_verticals_oteli_usecases_title = (): string => 'Что аллоя берёт на себя в вашем отеле.';
export const website_verticals_oteli_usecases_uc1_description = (): string =>
	'Гости звонят, чтобы узнать наличие номеров, забронировать или изменить бронирование — ИИ-ассистент обрабатывает запросы днём и ночью.';
export const website_verticals_oteli_usecases_uc1_f1 = (): string =>
	'Проверка наличия номеров и тарифов в реальном времени';
export const website_verticals_oteli_usecases_uc1_f2 = (): string =>
	'Мгновенная отправка подтверждения бронирования гостю';
export const website_verticals_oteli_usecases_uc1_f3 = (): string => 'Заявка в Telegram даже в 03:40';
export const website_verticals_oteli_usecases_uc1_label = (): string => 'Бронирование';
export const website_verticals_oteli_usecases_uc1_title = (): string => 'Обрабатывайте бронирования — круглосуточно.';
export const website_verticals_oteli_usecases_uc2_description = (): string =>
	'Бассейн подогревается? Можно с собакой? Как добраться? ИИ-ассистент мгновенно отвечает на типовые вопросы гостей из базы знаний отеля.';
export const website_verticals_oteli_usecases_uc2_f1 = (): string =>
	'Информация об удобствах — бассейн, спа, завтрак, парковка';
export const website_verticals_oteli_usecases_uc2_f2 = (): string =>
	'Правила проживания — размещение с животными, детские кроватки, ранний заезд';
export const website_verticals_oteli_usecases_uc2_f3 = (): string => 'Гость доезжает без звонка на ресепшен';
export const website_verticals_oteli_usecases_uc2_label = (): string => 'Вопросы гостей';
export const website_verticals_oteli_usecases_uc2_title = (): string => 'Отвечайте на частые вопросы — мгновенно.';
export const website_verticals_oteli_usecases_uc3_description = (): string =>
	'ИИ-ассистент автоматически звонит гостям с напоминаниями о заезде, выезде и деталях проживания — точно в срок.';
export const website_verticals_oteli_usecases_uc3_f1 = (): string =>
	'Напоминание о предстоящем заезде с деталями бронирования';
export const website_verticals_oteli_usecases_uc3_f2 = (): string =>
	'Уведомление о времени выезда и возможности продления';
export const website_verticals_oteli_usecases_uc3_f3 = (): string => 'Никаких споров об оплате при выезде';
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
	'Пусть ассистент познакомится с вашим меню. Проверьте его в разговоре — 60 минут бесплатно, без карты.';
export const website_verticals_restorany_cta_title = (): string => 'Освободите хостес для гостей в зале.';
export const website_verticals_restorany_hero_badge = (): string => 'Для ресторанов и доставки';
export const website_verticals_restorany_hero_subtitle = (): string =>
	'Гости ждут у входа, а по телефону спрашивают о меню и столике. аллоя отвечает по вашим правилам и собирает заявку.';
export const website_verticals_restorany_hero_title = (): string =>
	'Пятничный вечер не должен звучать короткими гудками.';
export const website_verticals_restorany_meta_description = (): string =>
	'ИИ-телефонный ассистент для ресторанов: бронь столика, вопросы по меню и банкеты — даже когда в зале аншлаг. Заявка приходит в Telegram.';
export const website_verticals_restorany_meta_title = (): string =>
	'ИИ-телефонный ассистент для ресторанов и доставки · аллоя';
export const website_verticals_restorany_nav_label = (): string => 'Рестораны';
export const website_verticals_restorany_nav_tagline = (): string => 'Меню и заявки на бронь.';
export const website_verticals_restorany_roles_title = (): string => 'Ассистенты, созданные для вашего ресторана.';
export const website_verticals_restorany_stats_s1 = (): string => '42%';
export const website_verticals_restorany_stats_s1label = (): string =>
	'ресторанов принимают заказы на доставку по телефону';
export const website_verticals_restorany_stats_s2 = (): string => '211,8 тыс.';
export const website_verticals_restorany_stats_s2label = (): string =>
	'заведений общепита работало в России на конец 2025 года';
export const website_verticals_restorany_stats_s3 = (): string => '4,29 трлн ₽';
export const website_verticals_restorany_stats_s3label = (): string =>
	'оборот рынка общественного питания России в 2025 году';
export const website_verticals_restorany_stats_source = (): string =>
	'Data Insight и ФРиО: телефонный опрос более 2 300 ресторанов в городах от 100 тыс. жителей, июль 2025 — доля заведений, а не заказов. «Контур.Фокус»: зарегистрированные юрлица и ИП общепита на конец 2025 года. BusinesStat: оборот всего общепита за 2025 год.';
export const website_verticals_restorany_usecases_title = (): string => 'Что аллоя берёт на себя в вашем ресторане.';
export const website_verticals_restorany_usecases_uc1_description = (): string =>
	'Гости звонят, ИИ-ассистент уточняет дату, время и количество персон, проверяет свободные столы и подтверждает бронь — без ожидания на линии.';
export const website_verticals_restorany_usecases_uc1_f1 = (): string =>
	'Проверка доступности столиков в реальном времени';
export const website_verticals_restorany_usecases_uc1_f2 = (): string =>
	'Учёт предпочтений гостя: зал, терраса, детский стульчик';
export const website_verticals_restorany_usecases_uc1_f3 = (): string => 'Стол занят гостем, а не бронью';
export const website_verticals_restorany_usecases_uc1_label = (): string => 'Бронирование';
export const website_verticals_restorany_usecases_uc1_title = (): string => 'Бронируйте столики — круглосуточно.';
export const website_verticals_restorany_usecases_uc2_description = (): string =>
	'Веганские блюда, аллергены, состав, калорийность — ассистент отвечает на основе загруженного меню и базы знаний ресторана.';
export const website_verticals_restorany_usecases_uc2_f1 = (): string =>
	'Ответы о составе, аллергенах и диетических опциях';
export const website_verticals_restorany_usecases_uc2_f2 = (): string =>
	'Информация об актуальном меню и сезонных предложениях';
export const website_verticals_restorany_usecases_uc2_f3 = (): string => 'Хостес не отвлекается на телефон';
export const website_verticals_restorany_usecases_uc2_label = (): string => 'Вопросы по меню';
export const website_verticals_restorany_usecases_uc2_title = (): string => 'Отвечайте на вопросы о меню — мгновенно.';
export const website_verticals_restorany_usecases_uc3_description = (): string =>
	'ИИ-ассистент обзванивает клиентов для подтверждения заказа, уточняет адрес и время доставки, сокращая отказы и ошибки курьеров.';
export const website_verticals_restorany_usecases_uc3_f1 = (): string =>
	'Исходящий обзвон для подтверждения каждого заказа';
export const website_verticals_restorany_usecases_uc3_f2 = (): string =>
	'Уточнение адреса, подъезда, домофона и времени';
export const website_verticals_restorany_usecases_uc3_f3 = (): string => 'Заказ собран и подтверждён без переспросов';
export const website_verticals_restorany_usecases_uc3_label = (): string => 'Подтверждение доставки';
export const website_verticals_restorany_usecases_uc3_title = (): string =>
	'Подтверждайте заказы на доставку — автоматически.';
export const website_verticals_restorany_usecases_uc4_description = (): string =>
	'Корпоративы, свадьбы, дни рождения — ассистент собирает все детали мероприятия по телефону и передаёт готовую заявку менеджеру.';
export const website_verticals_restorany_usecases_uc4_f1 = (): string =>
	'Сбор даты, формата и количества гостей мероприятия';
export const website_verticals_restorany_usecases_uc4_f2 = (): string => 'Уточнение бюджета и пожеланий по меню';
export const website_verticals_restorany_usecases_uc4_f3 = (): string =>
	'Менеджер получает готовую заявку, а не пересказ';
export const website_verticals_restorany_usecases_uc4_label = (): string => 'Банкеты';
export const website_verticals_restorany_usecases_uc4_title = (): string =>
	'Принимайте заявки на банкеты — без участия менеджера.';
export const website_verticals_sources_label = (): string => 'Источники: ';
export const website_vslegacy_alloya_header = (): string => 'аллоя';
export const website_vslegacy_alloya_point1 = (): string => 'Разговор своими словами, а не по заготовке';
export const website_vslegacy_alloya_point2 = (): string => 'Можно перебить, уточнить и поправить себя';
export const website_vslegacy_alloya_point3 = (): string => 'Находит ответ в ваших документах';
export const website_vslegacy_alloya_point4 = (): string => 'Новые цены — просто обновите документ';
export const website_vslegacy_alloya_point5 = (): string => 'Сам разбирает ошибки и учится на них';
export const website_vslegacy_alloya_point6 = (): string => 'Импровизирует — ему нужны ваши знания';
export const website_vslegacy_legacy_header = (): string => 'Голосовой робот';
export const website_vslegacy_legacy_point1 = (): string => 'Выслушиваете заготовку вместо ответа';
export const website_vslegacy_legacy_point2 = (): string => 'Перебили — всё равно дочитывает до конца';
export const website_vslegacy_legacy_point3 = (): string => 'Вопрос не по шаблону — «Я вас не понял»';
export const website_vslegacy_legacy_point4 = (): string => 'Новые цены — снова переделывать ответы';
export const website_vslegacy_legacy_point5 = (): string => 'Одна и та же ошибка — звонок за звонком';
export const website_vslegacy_legacy_point6 = (): string => 'Зато предсказуем: скажет ровно то, что задано';
export const website_vslegacy_subtitle = (): string => 'Когда разговор пошёл не по плану.';
export const website_vslegacy_technology_link = (): string => 'Как мы это проверяем';
export const website_vslegacy_title = (): string => 'Не из тех роботов.';

export const website_nav_mcp = (): string => 'MCP';
export const website_mcp_meta_title = (): string => 'MCP-сервер для голосовых ИИ-агентов · аллоя';
export const website_mcp_meta_description = (): string =>
	'Подключите ИИ-агента к телефонии аллоя через MCP: поручайте звонки голосовому ассистенту и получайте результаты, расшифровки и записи прямо в чате.';
export const website_mcp_hero_title = (): string => 'Телефония для вашего ИИ-агента.';
export const website_mcp_hero_subtitle = (): string => 'Ваш агент ведёт процесс. аллоя — разговор.';
export const website_mcp_intro = (): string =>
	'Уточнить доставку, напомнить о встрече, связаться с клиентом — поручите это агенту. Выбранный ассистент аллоя проведёт разговор, а результат вернётся в ваш чат или процесс.';
export const website_mcp_tools_title = (): string => 'Что умеет агент.';
export const website_mcp_tool_makecall_title = (): string => 'Исходящий звонок';
export const website_mcp_tool_makecall_desc = (): string =>
	'Поручите ассистенту позвонить сейчас или в назначенное время.';
export const website_mcp_tool_calls_title = (): string => 'История звонков';
export const website_mcp_tool_calls_desc = (): string => 'Список звонков с фильтрами по статусу и направлению.';
export const website_mcp_tool_call_title = (): string => 'Детали звонка';
export const website_mcp_tool_call_desc = (): string => 'Статус звонка, резюме и результаты действий.';
export const website_mcp_tool_transcript_title = (): string => 'Расшифровка';
export const website_mcp_tool_transcript_desc = (): string =>
	'Полная расшифровка разговора по репликам — собеседник и ассистент.';
export const website_mcp_tool_recording_title = (): string => 'Запись разговора';
export const website_mcp_tool_recording_desc = (): string => 'Временная защищённая ссылка на аудиозапись звонка.';
export const website_mcp_tool_assistants_title = (): string => 'Ассистенты';
export const website_mcp_tool_assistants_desc = (): string => 'Список ассистентов — выберите, кто будет вести звонок.';
export const website_mcp_tool_cancel_title = (): string => 'Отмена звонка';
export const website_mcp_tool_cancel_desc = (): string => 'Отмените запланированный звонок, пока набор ещё не начался.';
export const website_mcp_tool_numbers_title = (): string => 'Номера';
export const website_mcp_tool_numbers_desc = (): string =>
	'Список подключённых номеров — выберите, с какого номера звонить.';
export const website_mcp_tool_search_title = (): string => 'Поиск по разговорам';
export const website_mcp_tool_search_desc = (): string => 'Поиск по словам в расшифровках и резюме звонков.';
export const website_mcp_connect_title = (): string => 'В терминале и редакторе.';
export const website_mcp_setup_key_title = (): string => 'Создайте API-ключ';
export const website_mcp_setup_connection_title = (): string => 'Подключите аллоя';
export const website_mcp_setup_verify_title = (): string => 'Проверьте подключение';
export const website_mcp_setup_approval_title = (): string => 'Настройте подтверждение';
export const website_mcp_connect_desc = (): string =>
	'Создайте отдельный API-ключ с доступом «Звонки и данные» и сроком 30 дней. Он действует в вашем рабочем пространстве — храните его как пароль.';
export const website_mcp_client_config = (): string => 'Добавьте сервер аллоя в конфигурацию клиента:';
export const website_mcp_client_verify = (): string =>
	'Подключитесь к серверу и попросите агента показать ассистентов аллоя. Эта проверка никому не звонит. Перед платным звонком подтверждайте номер, цель и выбранного ассистента.';
export const website_mcp_client_key_env = (): string =>
	'Замените только <ваш ключ>. Выполните команду в терминале, из которого запустите клиент. Ссылку на ALLOYA_API_KEY в конфигурации оставьте как есть.';
export const website_mcp_client_key_input = (): string =>
	'Этот пример — для агента в панели Chat, не для Agent Host. VS Code запросит ключ при первом подключении. Ссылку ${input:alloya-api-key} оставьте как есть — ключ не нужно вписывать в JSON.';
export const website_mcp_claude_setup = (): string =>
	'Добавьте правила подтверждения звонка и отмены в .claude/settings.local.json. Запустите Claude Code в этом терминале, проверьте подключение командой /mcp и попросите показать ассистентов аллоя. Используйте интерактивный режим, без обхода разрешений.';
export const website_mcp_docs = (i: { client: string }): string => `Документация ${i.client}`;
export const website_mcp_cta_title = (): string => 'Готовы поручить звонки?';
export const website_mcp_cta_subtitle = (): string => 'Создайте API-ключ и начните за несколько минут.';
export const website_mcp_cta_button = (): string => 'Создать API-ключ';
export const website_mcp_faq_title = (): string => 'Частые вопросы.';
export const website_mcp_faq_subtitle = (): string => 'Коротко о подключении и возможностях.';
export const website_mcp_faq_q1 = (): string => 'Что такое MCP-сервер аллоя?';
export const website_mcp_faq_a1 = (): string =>
	'Это подключение вашего ИИ-агента к телефонии аллоя. Агент передаёт задачу, голосовой ассистент аллоя проводит звонок. Через MCP агент получает результаты и может запросить расшифровку или запись.';
export const website_mcp_faq_q2 = (): string => 'Каких ИИ-агентов можно подключить?';
export const website_mcp_faq_a2 = (): string =>
	'Клиентов с поддержкой удалённого MCP: Claude Code, Yandex AI Studio, VS Code, Gemini CLI, DeepSeek Harness, OpenClaw и Hermes. В n8n звонок можно добавить как обычный шаг процесса. Способ настройки зависит от клиента; сервер использует Streamable HTTP.';
export const website_mcp_faq_q3 = (): string => 'Как агент аутентифицируется?';
export const website_mcp_faq_a3 = (): string =>
	'По отдельному API-ключу рабочего пространства — через X-API-Key или Authorization: Bearer. Для звонков достаточно доступа «Звонки и данные». Задайте срок действия ключа.';
export const website_mcp_faq_q4 = (): string => 'Может ли агент совершать настоящие звонки?';
export const website_mcp_faq_a4 = (): string =>
	'Да. Звонки платные; действуют проверки направления, баланса и подключённого номера. Настройте своего агента так, чтобы перед набором он показывал номер, цель и выбранного ассистента и ждал вашего подтверждения. Подтверждение настраивается в клиенте; API-ключ сам по себе его не требует.';
export const website_mcp_faq_q5 = (): string => 'Сколько это стоит?';
export const website_mcp_faq_a5 = (): string =>
	'MCP входит в тариф без доплаты. Минуты звонков оплачиваются по условиям вашего тарифа.';
export const website_mcp_faq_q6 = (): string => 'Как проверить подключение без агента?';
export const website_mcp_faq_a6 = (): string =>
	'При необходимости запустите официальный MCP Inspector командой npx @modelcontextprotocol/inspector. Укажите адрес сервера и ключ, чтобы посмотреть доступные инструменты.';
export const website_mcp_faq_q7 = (): string => 'Завершённый звонок означает, что задача выполнена?';
export const website_mcp_faq_a7 = (): string =>
	'Завершённый звонок — ещё не выполненная задача. Результаты действий отдельно показывают подтверждение, принятие запроса или неопределённость.';
export const website_mcp_faq_q8 = (): string => 'Что произойдёт, если отключить ключ?';
export const website_mcp_faq_a8 = (): string =>
	'Больше не нужен агент? Отключите его ключ в настройках. Новые запросы будут отклонены; уже начатую работу это не отменяет.';

export const website_mcp_integrations_title = (): string => 'С чего начнём?';
export const website_mcp_integrations_subtitle = (): string => 'Подключение к ИИ-агентам и процессам n8n.';
export const website_mcp_integration_n8n_desc = (): string => 'Звонки в вашем процессе.';
export const website_mcp_integration_aistudio_desc = (): string => 'Платформа ИИ-агентов Яндекса.';
export const website_mcp_integration_openclaw_desc = (): string => 'Персональный ИИ-агент.';
export const website_mcp_integration_hermes_desc = (): string => 'Открытый ИИ-агент от Nous Research.';

export const website_mcp_integration_steps_title = (): string => 'Как подключить.';
export const website_mcp_integration_key_private = (): string =>
	'Сохраните ключ в указанном файле окружения вместо <ваш ключ>. Ссылку ${ALLOYA_API_KEY} в конфигурации оставьте как есть. Не публикуйте файл с ключом.';
export const website_mcp_integration_check = (): string => 'Проверка подключения';

export const website_mcp_aistudio_meta_title = (): string => 'Голосовая телефония для Yandex AI Studio · аллоя';
export const website_mcp_aistudio_meta_description = (): string =>
	'Подключите агентов Yandex AI Studio к телефонии аллоя через MCP Hub. Поручайте звонки голосовому ассистенту и получайте результаты. Настройка и проверка.';
export const website_mcp_aistudio_hero_title = (): string => 'Подключите Yandex AI Studio к телефонии.';
export const website_mcp_aistudio_hero_subtitle = (): string =>
	'Звонки, расшифровки и результаты — прямо в агентах AI Studio.';
export const website_mcp_aistudio_intro = (): string =>
	'Агент AI Studio передаёт задачу через MCP Hub. С клиентом разговаривает выбранный вами голосовой ассистент аллоя.';
export const website_mcp_aistudio_key_note = (): string =>
	'В форме AI Studio замените <ваш ключ> на созданный API-ключ. Здесь ключ вводится напрямую, а не через переменную окружения.';

export const website_mcp_journey_title = (): string => 'Первый звонок.';
export const website_mcp_journey_request = (): string =>
	'Подготовь звонок клиенту на <номер>: уточнить время доставки. Покажи номер и выбранного ассистента — я подтвержу.';
export const website_mcp_aistudio_step_add = (): string =>
	'В AI Studio откройте Agent Atelier → «MCP-серверы». Создайте внешний сервер с именем alloya и укажите параметры подключения:';
export const website_mcp_aistudio_step_use = (): string =>
	'Нажмите «Подключиться», отметьте инструменты аллоя и сохраните сервер. Подключите его к агенту и попросите показать список ассистентов — эта проверка никому не звонит.';

export const website_mcp_openclaw_meta_title = (): string => 'Голосовая телефония для OpenClaw · аллоя';
export const website_mcp_openclaw_meta_description = (): string =>
	'Подключите OpenClaw к телефонии аллоя через MCP. Поручайте звонки голосовому ассистенту и получайте результаты в чате. Настройка и первая проверка.';
export const website_mcp_openclaw_hero_title = (): string => 'Подключите OpenClaw к телефонии.';
export const website_mcp_openclaw_hero_subtitle = (): string =>
	'Звонки, расшифровки и результаты — прямо в чате OpenClaw.';
export const website_mcp_openclaw_intro = (): string =>
	'Вы ставите задачу в OpenClaw. С клиентом разговаривает выбранный вами голосовой ассистент аллоя.';
export const website_mcp_openclaw_step_add = (): string => 'Добавьте сервер аллоя в конфигурацию OpenClaw:';
export const website_mcp_openclaw_step_use = (): string =>
	'Перезапустите OpenClaw и проверьте подключение в терминале:';

export const website_mcp_hermes_meta_title = (): string => 'Голосовая телефония для Hermes Agent · аллоя';
export const website_mcp_hermes_meta_description = (): string =>
	'Подключите Hermes Agent к телефонии аллоя через MCP. Поручайте звонки голосовому ассистенту и получайте результаты в чате. Настройка и первая проверка.';
export const website_mcp_hermes_hero_title = (): string => 'Подключите Hermes Agent к телефонии.';
export const website_mcp_hermes_hero_subtitle = (): string => 'Звонки, расшифровки и результаты — прямо в чате Hermes.';
export const website_mcp_hermes_intro = (): string =>
	'Вы ставите задачу в Hermes. С клиентом разговаривает выбранный вами голосовой ассистент аллоя.';
export const website_mcp_hermes_step_add = (): string => 'Добавьте сервер аллоя в конфигурацию Hermes:';
export const website_mcp_hermes_step_use = (): string =>
	'Перезапустите Hermes, чтобы загрузить ключ, и обновите инструменты командой в чате:';

export const website_mcp_n8n_meta_title = (): string => 'n8n: звонки через MCP · аллоя';
export const website_mcp_n8n_meta_description = (): string =>
	'Добавьте звонки ИИ-ассистента в процессы n8n через MCP. Настройка подключения, готовый процесс и результаты действий без отдельного ИИ-агента.';
export const website_mcp_n8n_hero_title = (): string => 'Ваш процесс. Теперь со звонками.';
export const website_mcp_n8n_hero_subtitle = (): string => 'Подключите аллоя к n8n через MCP.';
export const website_mcp_n8n_intro = (): string =>
	'Заказу нужно уточнение? n8n передаст задачу, выбранный ассистент аллоя поговорит с клиентом, а процесс получит статус звонка и результаты действий. Отдельный ИИ-агент не нужен.';
export const website_mcp_n8n_step_key = (): string =>
	'Создайте отдельный API-ключ «Звонки и данные» на 30 дней. В n8n выберите Bearer Auth и вставьте ключ в Bearer Token без префикса Bearer.';
export const website_mcp_n8n_key_note = (): string =>
	'Ключ действует во всём рабочем пространстве. Храните его только в учётных данных. Для данных клиентов используйте n8n с обработкой в РФ.';
export const website_mcp_n8n_step_add = (): string =>
	'Выберите эти учётные данные в четырёх узлах MCP Client. Параметры подключения уже заданы:';
export const website_mcp_n8n_step_use = (): string =>
	'Оставьте mode: discover и запустите процесс. В «Проверить запрос» появятся первые 100 ассистентов и номеров. Сохраните нужные ID. Этот запуск никому не звонит.';
export const website_mcp_n8n_workflow_title = (): string => 'От задачи — к разговору.';
export const website_mcp_n8n_workflow_subtitle = (): string => 'Готовый процесс для одного согласованного звонка.';
export const website_mcp_n8n_import_title = (): string => 'Импортируйте процесс';
export const website_mcp_n8n_download = (): string => 'Скачать процесс';
export const website_mcp_n8n_import = (): string =>
	'Импортируйте файл в n8n. Процесс запускается вручную и по умолчанию только читает данные — звонков не будет.';
export const website_mcp_n8n_review_title = (): string => 'Подтвердите звонок';
export const website_mcp_n8n_review = (): string =>
	'В «Параметры звонка» укажите получателя, цель, ID ассистента и исходящего номера, постоянный client_reference. Проверьте данные и включите mode: call. Ручной запуск подтверждает платный звонок — дополнительного подтверждения не будет.';
export const website_mcp_n8n_review_note = (): string =>
	'В approval_expires_at укажите будущую дату и время с часовым поясом — не более 30 минут от текущего момента.';
export const website_mcp_n8n_result_title = (): string => 'Получите результат';
export const website_mcp_n8n_result = (): string =>
	'Откройте «Результат наблюдения»: там будут статус звонка, доступный итог и результаты действий.';
export const website_mcp_n8n_result_note = (): string =>
	'Если ожидание закончилось, проверьте звонок в аллоя: он мог ещё не завершиться.';
export const website_mcp_n8n_faq_title = (): string => 'Перед автоматизацией.';
export const website_mcp_n8n_faq_subtitle = (): string => 'Повторы, ошибки и работа с данными.';
export const website_mcp_n8n_faq_q1 = (): string => 'Как повторить запрос без нового звонка?';
export const website_mcp_n8n_faq_a1 = (): string =>
	'Сохраните client_reference у исходной задачи и передавайте тот же идентификатор с теми же параметрами. Не создавайте его заново при каждом запуске. Защита действует, пока звонок остаётся в истории аллоя; после удаления звонка повтор может создать новый.';
export const website_mcp_n8n_faq_q2 = (): string => 'Что делать при ошибке или долгом ожидании?';
export const website_mcp_n8n_faq_a2 = (): string =>
	'Процесс проверяет статус до 20 раз с паузой 15 секунд. Истёкшее ожидание не отменяет сам звонок. Ошибка связи тоже не доказывает, что звонок не создан: не запускайте его заново с другим идентификатором. Если call_id уже получен, проверьте его через get_call. При ошибке доступа проверьте срок действия и отзыв ключа.';
export const website_mcp_n8n_faq_q3 = (): string => 'Можно ли считать заказ подтверждённым?';
export const website_mcp_n8n_faq_a3 = (): string =>
	'Нет, одного статуса completed недостаточно. Смотрите результаты конкретных действий: accepted означает принятие запроса, unknown — неопределённый результат. Даже confirmed относится к отдельной операции, а не ко всей задаче. Не повторяйте действие с неизвестным исходом автоматически. Нужные реплики смотрите в карточке звонка аллоя — этот процесс не загружает расшифровку.';
export const website_mcp_n8n_faq_q4 = (): string => 'Как подключить к рабочему процессу?';
export const website_mcp_n8n_faq_a4 = (): string =>
	'Сначала проверьте пример на своём тестовом номере. Затем передавайте данные из вашей системы, сохранив проверку получателя, полномочий и бюджета до звонка. Разместите обработку персональных данных в РФ и ограничьте хранение истории выполнений n8n. API-ключ не заменяет согласование звонка и не отменяет уже начатую работу при отзыве.';

export const website_forwarding_meta_title = (): string =>
	'Переадресация на ИИ-ассистента: коды всех операторов · аллоя';
export const website_forwarding_meta_description = (): string =>
	'Подключите переадресацию «по неответу» за 5 минут: универсальные GSM-коды для МТС, Билайна, МегаФона, t2 и Yota. Номер остаётся вашим, отключается одним кодом.';
export const website_forwarding_hero_badge = (): string => 'Свой номер остаётся';
export const website_forwarding_hero_title = (): string => 'Один код. И ни одного пропущенного.';
export const website_forwarding_hero_subtitle = (): string =>
	'Номер остаётся вашим — переносить ничего не нужно. Сначала звонит ваш телефон, а трубку на неотвеченных берёт аллоя.';
export const website_forwarding_ops_title = (): string => 'Выберите оператора.';
export const website_forwarding_ops_other = (): string => 'Другие операторы.';
export const website_forwarding_ops_any = (): string => 'Любой другой оператор';
export const website_forwarding_ops_subtitle = (): string =>
	'Коды одинаковые — это стандарт GSM. Мы разложили настройки для каждого.';
export const website_forwarding_codes_title = (): string => 'Все коды в одном месте.';
export const website_forwarding_codes_subtitle = (): string => 'Работают у МТС, Билайна, МегаФона, t2 и Yota.';
export const website_forwarding_codes_col_mode = (): string => 'Режим';
export const website_forwarding_codes_col_activate = (): string => 'Включить';
export const website_forwarding_codes_col_check = (): string => 'Проверить';
export const website_forwarding_codes_col_deactivate = (): string => 'Выключить';
export const website_forwarding_timer_note = (): string =>
	'Время ожидания до переадресации задаётся кодом вида **61*<номер>**20# — от 5 до 30 секунд с шагом 5. Поддерживается большинством операторов.';
export const website_forwarding_masteroff_note = (): string => 'Передумали — ##002# отключает все переадресации разом.';
export const website_forwarding_apps_note = (): string =>
	'То же самое настраивается в приложении оператора — ищите раздел «Переадресация» или «Управление вызовами».';
export const website_forwarding_step1_title = (): string => 'Возьмите номер-приёмник';
export const website_forwarding_step1_description = (): string =>
	'аллоя выдаёт его при подключении номера: Кабинет → «Номера». На него будут уходить ваши неотвеченные звонки.';
export const website_forwarding_step2_title = (): string => 'Наберите код переадресации';
export const website_forwarding_step2_description = (): string =>
	'На своём телефоне: **61*, номер приёмника, # — и вызов. Это режим «по неответу»: сначала звонит ваш телефон.';
export const website_forwarding_step3_title = (): string => 'Проверьте и позвоните себе';
export const website_forwarding_step3_description = (): string =>
	'Код *#61# покажет статус. Позвоните на свой номер с другого телефона и не берите трубку — ответит ИИ-ассистент.';
export const website_forwarding_steps_title = (): string => 'Настройка за три шага.';
export const website_forwarding_steps_subtitle = (): string =>
	'Пять минут. Без переноса номера и визита в салон связи.';
export const website_forwarding_cta_title = (): string => 'Начните с пропущенных.';
export const website_forwarding_cta_subtitle = (): string =>
	'60 бесплатных минут, запуск за 5 минут, без карты. Отключить переадресацию можно в любой момент.';
export const website_forwarding_crosslink = (): string => 'Коды переадресации МТС, Билайна, МегаФона, t2 и Yota';

export const website_forwarding_mts_meta_title = (): string =>
	'Переадресация по неответу на МТС: коды и настройка · аллоя';
export const website_forwarding_mts_meta_description = (): string =>
	'Как включить переадресацию «по неответу» на МТС: код **61*, проверка *#61#, отключение ##61#. Пропущенные звонки берёт ИИ-ассистент, номер остаётся вашим.';
export const website_forwarding_mts_hero_title = (): string => 'Переадресация на МТС. Один код — и пропущенных нет.';
export const website_forwarding_beeline_meta_title = (): string =>
	'Переадресация по неответу на Билайне: коды и настройка · аллоя';
export const website_forwarding_beeline_meta_description = (): string =>
	'Как включить переадресацию «по неответу» на Билайне: код **61*, проверка *#61#, отключение ##61#. Пропущенные звонки берёт ИИ-ассистент, номер остаётся вашим.';
export const website_forwarding_beeline_hero_title = (): string =>
	'Переадресация на Билайне. Один код — и пропущенных нет.';
export const website_forwarding_megafon_meta_title = (): string =>
	'Переадресация по неответу на МегаФоне: коды и настройка · аллоя';
export const website_forwarding_megafon_meta_description = (): string =>
	'Как включить переадресацию «по неответу» на МегаФоне: код **61*, проверка *#61#, отключение ##61#. Пропущенные звонки берёт ИИ-ассистент, номер остаётся вашим.';
export const website_forwarding_megafon_hero_title = (): string =>
	'Переадресация на МегаФоне. Один код — и пропущенных нет.';
export const website_forwarding_t2_meta_title = (): string =>
	'Переадресация по неответу на t2: коды и настройка · аллоя';
export const website_forwarding_t2_meta_description = (): string =>
	'Как включить переадресацию «по неответу» на t2: код **61*, проверка *#61#, отключение ##61#. Пропущенные звонки берёт ИИ-ассистент, номер остаётся вашим.';
export const website_forwarding_t2_hero_title = (): string => 'Переадресация на t2. Один код — и пропущенных нет.';
export const website_forwarding_yota_meta_title = (): string =>
	'Переадресация по неответу на Yota: коды и настройка · аллоя';
export const website_forwarding_yota_meta_description = (): string =>
	'Как включить переадресацию «по неответу» на Yota: код **61*, проверка *#61#, отключение ##61#. Пропущенные звонки берёт ИИ-ассистент, номер остаётся вашим.';
export const website_forwarding_yota_hero_title = (): string => 'Переадресация на Yota. Один код — и пропущенных нет.';

export const website_pricing_faq_forwardingcost_q = (): string => 'Сколько стоит переадресация у оператора?';
export const website_pricing_faq_forwardingcost_a = (): string =>
	'Это услуга вашего оператора и тарифицируется по вашему тарифу: у большинства операторов минуты переадресации списываются из пакета, как обычный исходящий. Точные условия — в описании тарифа.';
export const website_pricing_faq_forwardingclient_q = (): string => 'Что услышит звонящий?';
export const website_pricing_faq_forwardingclient_a = (): string =>
	'Обычные гудки, а затем голос ассистента — как будто трубку взял сотрудник. Без «переключаем ваш звонок» и повторного набора.';

export const website_voicerobot_meta_title = (): string =>
	'Голосовой робот для бизнеса без скриптов — ИИ-ассистент · аллоя';
export const website_voicerobot_meta_description = (): string =>
	'Голосовой ИИ-ассистент для приёма звонков и обзвона клиентов. Отвечает по вашей базе знаний, уточняет детали, принимает заявки. Послушайте аллоя в демо.';
export const website_voicerobot_steps_title = (): string => 'Скрипт кончается. Разговор — нет.';
export const website_voicerobot_steps_subtitle = (): string =>
	'Вопрос, уточнение, новые условия — разговор редко идёт по заготовке.';
export const website_voicerobot_step1_title = (): string => 'Вопрос не по сценарию';
export const website_voicerobot_step1_description = (): string =>
	'Робот отвечает «я вас не понял». ИИ-ассистент находит ответ на основе ваших документов и говорит по делу.';
export const website_voicerobot_step2_title = (): string => 'Клиент перебивает';
export const website_voicerobot_step2_description = (): string =>
	'Заготовка звучит дальше, хотя вопрос уже другой. аллоя можно перебить — и уточнить, что вы имели в виду.';
export const website_voicerobot_step3_title = (): string => 'Поменялись цены';
export const website_voicerobot_step3_description = (): string =>
	'Не нужно переписывать каждую реплику. Обновите документ в базе знаний — он станет источником ответов.';
export const website_voicerobot_hero_badge = (): string => 'Не скриптовый бот';
export const website_voicerobot_hero_title = (): string => 'Голосовой робот, который не звучит как робот.';
export const website_voicerobot_hero_subtitle = (): string =>
	'Не «нажмите один», а «чем помочь?». аллоя отвечает на вопросы, уточняет детали и принимает заявки — по вашим правилам.';
export const website_voicerobot_cta_title = (): string => 'Замените скрипт на ИИ-сотрудника.';
export const website_voicerobot_cta_subtitle = (): string =>
	'Выберите роль. Через пять минут — первый пробный разговор. 60 минут бесплатно, без карты.';

export const website_nav_scn_missedcalls = (): string => 'Пропущенные звонки';
export const website_nav_scn_missedcalls_tagline = (): string => 'ИИ подхватывает, когда никто не ответил.';
export const website_nav_scn_voicerobot = (): string => 'Голосовой робот';
export const website_nav_scn_voicerobot_tagline = (): string => 'Живой разговор вместо скрипта.';
export const website_nav_scn_forwarding = (): string => 'Переадресация';
export const website_nav_scn_forwarding_tagline = (): string => 'Номер остаётся вашим — ничего не переносить.';

export const website_nav_group_industries = (): string => 'По отрасли';
export const website_nav_group_scenarios = (): string => 'По задаче';
