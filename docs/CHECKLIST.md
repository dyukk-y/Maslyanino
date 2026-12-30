# Сверка с заданием

Сверено с `docs/PROMPT.md` 30.12.2026. «Живьём» — запускалось на настоящих страницах. «Подмена» — настоящий код бота, но вместо серверов Telegram тестовая заглушка `tests/fake_tg.py`.

## Главное, чего не проверено

- **ВК** — ни одного живого запроса: нет сервисного ключа. Код проверен на подставных ответах.
- **Настоящая группа Telegram** — нет токена. Права, темы и отправка проверены на подмене.
- **Языковая модель, MAX Bot API, Telethon** — нет ключей и аккаунта. Проверены на подставных ответах, по умолчанию выключены.
- **Справочник** пуст: официальные сайты из среды разработки недоступны, а выдумывать телефоны нельзя.

## 2. Инструменты парсинга

| Пункт | Состояние | Чем подтверждено |
|---|---|---|
| Единый интерфейс и модель поста | сделано | `collectors/base.py`, все сборщики проходят `test_collectors.py` |
| ВК: `wall.get`, реклама, репост, закреп, первоисточник, вложения | сделано, живьём не проверено | `test_vk_repost_ad_photo_markup`, `test_vk_pinned_is_not_new` |
| ВК: закрытая стена, удалённое сообщество, лимит, неверный ключ | сделано, живьём не проверено | `test_vk_errors`, `test_vk_check_closed_and_person`, `test_vk_rate_limit_and_missing_key` |
| Telegram: лента `t.me/s`, листание, отдельный пост | сделано | живьём, 7 каналов; `test_tg_feed`, `test_tg_pages_back_to_cursor` |
| Telegram: канал без веб-просмотра | сделано | живьём; `test_tg_without_web_preview` |
| Telegram: бот — админ канала | сделано | подмена, `test_channel_where_bot_is_admin` |
| Telegram: Telethon | сделано, живьём не проверено | `test_telethon.py` |
| MAX: `__data.json` и распаковщик | сделано | живьём, канал администрации; `test_max_live_shape`, `test_unflatten_special_and_cycle` |
| MAX: запасной разбор HTML | сделано | живьём, 10 из 10 текстов совпали с JSON; `test_max_falls_back_to_plain_page` |
| MAX: Bot API | сделано, живьём не проверено | `test_max_bot_reads_channel` |
| Курсор, интервал и его подстройка | сделано | `test_second_run_brings_no_duplicates`, `test_interval_follows_frequency` |
| Паузы, повторы, таймауты, стоп после 5 ошибок | сделано | `test_http_retries_then_reports`, `test_paused_after_five_errors` |
| Пустая лента и сменившаяся вёрстка — ошибка | сделано | `test_empty_feed_after_posts_is_an_error`, `test_tg_layout_changed`, `test_max_format_changed` |
| Прокси для Bot API и для источника, картинки идут через него же | сделано, с живым прокси не проверено | `test_dead_image_server_does_not_slow_down_reading` |

## 3. Источники

| Пункт | Состояние | Чем подтверждено |
|---|---|---|
| Добавление ссылкой, 5 постов после фильтров, выбор темы | сделано | живые источники + подмена бота; `test_owner_adds_source_by_link` |
| Много ссылок, выгрузка и загрузка файлом | сделано | `test_many_links_and_export_import` |
| Пауза, интервал, доверие, режим, стоп-слова, фото, полный текст | сделано | `bot/admin/sources.py`, `test_every_button_leads_somewhere` |
| Кандидаты | сделано | `test_candidates_from_reposts_and_links` |
| 2–3 сообщества на каждой площадке для проверки | частично | Telegram — 7, MAX — 1, ВК — 0 |

## 4. Темы

| Пункт | Состояние | Чем подтверждено |
|---|---|---|
| Два вида, автоматическое и ручное переключение | сделано | `test_topic_kind_switches_by_itself` |
| Своя тема не дублируется в сборные, срочное — по переключателю | сделано | `test_urgent_leaves_own_topic_only_by_switch` |
| 12 стартовых тем, `/setup`, `/bind` | сделано | подмена, `test_setup_creates_topics_once`, `test_bind_existing_topic` |
| Набор тем проверен на реальных постах | частично | «Работа» и «Попутчики» в найденных каналах почти пустые; оставлены, потому что наполняются объявлениями жителей и ВК |

## 5. Конвейер

| Пункт | Состояние | Чем подтверждено |
|---|---|---|
| Антиреклама по баллам, объяснение модератору | сделано | `test_unmarked_ads_are_rejected`, `test_ads_from_real_life_do_not_pass` |
| Что не реклама | сделано | `test_normal_posts_pass_to_right_topic`, `test_news_with_ad_words_reaches_a_person` |
| Кнопки дообучают, журнал отсеянного, «вернуть» | сделано | `test_ad_buttons_teach_and_return`, `test_learning_shifts_score`, `test_rejected_log_and_return` |
| Антимусор, поднятые старые записи | сделано | `test_junk`, `test_old_post_raised_again` |
| Не публиковать никогда, текст не хранить | сделано | `test_people.py`, `test_forbidden_leaves_no_text`, выборка ниже |
| Только вручную | сделано | `test_sensitive_goes_to_human_only` |
| Местность | частично | `test_local_forms`, `test_not_local`; список сёл с официальным не сверен |
| Дубли между площадками, вторая пометка | сделано | `test_same_post_on_three_platforms`, `test_second_platform_is_added_to_published_mark` |
| Тема: правила, затем модель с лимитом расходов | сделано, модель живьём не проверена | `test_topics_are_right`, `test_daily_limit_is_never_exceeded` |
| Оформление и пометка | сделано | `test_render.py`, живой предпросмотр |
| Режимы, срочное, ночь, `retry_after` | сделано | `test_modes`, `test_night_only_urgent_and_interval`, `test_retry_after_returns_to_queue` |
| Не выходит дважды | сделано | `test_claim_only_once_and_crash_is_not_repeated`, `test_broken_connection_is_never_repeated` |
| Архив не вываливается | сделано | живые источники; `test_first_import_does_not_dump_archive` |
| 48 часов следим за исходным постом | сделано | `test_source_post_is_watched_for_48_hours` |

## 6–9. Помощник, чат, реклама, пульт

| Пункт | Состояние | Чем подтверждено (всё на подмене Telegram) |
|---|---|---|
| Меню, поиск, вопрос боту | сделано | `test_search_word_forms`, `test_search_question_and_no_invention` |
| Подписки, дайджест, тихие часы | сделано | `test_subscriptions_notice_quiet_and_digest` |
| Объявление, срок, «Продано» | сделано | `test_listing_full_path`, `test_listing_expires_with_reminder` |
| Новость от жителя анонимно | сделано | `test_resident_news_is_anonymous` |
| Справочник | частично | разделы и ввод готовы (`test_directory`), данных нет |
| «Пост про меня — уберите», удаление данных | сделано | `test_remove_post_about_me`, `test_wipe_my_data` |
| Новичок, спам, флуд, массовый заход, лестница | сделано | `test_guard.py` |
| Не та тема, `/report`, отмена, админов не трогать | сделано | `test_wrong_topic_is_a_hint_not_a_removal`, `test_report_flow`, `test_spam_ladder_and_undo`, `test_admins_and_staff_are_untouchable` |
| Заявка на рекламу: весь путь, список, напоминание | сделано | `test_ad_request_full_path`, `test_ad_reject_and_reminder` |
| Бот сам рекламу не публикует | сделано | `test_never_goes_out_by_itself` |
| Сводка, модерация, очередь, стоп-кран, роли, рассылка, журнал, копия, здоровье | сделано | `test_bot.py`, `test_care_makes_daily_backup_and_forgets_old_rejected` |
| Права на сервере при каждом нажатии | сделано | `test_stranger_cannot_use_admin_buttons`, `test_rights_checked_again_on_text_answer`, `test_staff_screens_have_permissions` |

## 10. Архитектура

| Пункт | Состояние | Чем подтверждено |
|---|---|---|
| Один процесс `python -m vestnik` | сделано | `test_whole_process_starts_works_and_stops` |
| Docker | сделано | образ собран и запущен; `docker compose` не запускался |
| `doctor`, `preview` | сделано | запускались; `preview` — на живых страницах Telegram и MAX |
| Журналы без токенов и телефонов | сделано | `test_logs_hide_secrets_and_phones` |
| Копия базы раз в сутки | сделано | `test_care_makes_daily_backup_and_forgets_old_rejected` |

## 12. Пороги

Собрано около 1400 постов из Telegram и MAX, размечены вручную. Постов ВК нет. «Первый прогон» — посты, которых правила раньше не видели; это честная оценка. «После правок» — те же посты, когда ошибки исправлены.

| Порог | Первый прогон | После правок |
|---|---|---|
| Обсуждения людей: 0 вышло бы само | 2 из 450 (в последних двух выборках 0 из 233) | 0 из 561 |
| Нормальных постов потеряно, не больше 3% | 10 из 310 — 3,2% | 0 из 477 |
| Тема верна, не ниже 90% | 187 из 202 — 92,6% | 301 из 316 — 95,3% |
| Пропущено рекламы, не больше 5% | 4 из 16 — **порог не пройден**, примеров мало | 0 из 22 |
| Повторных публикаций: 0 | 0 | 0 |

- Рекламы в открытых каналах мало, поэтому её порог подтверждён слабо. Проверять на пабликах ВК.
- Потерянный пост не выходит, но остаётся в журнале отсеянного, и его можно вернуть.
- В репозитории лежит обезличенная часть, 370 постов: `tests/data/sample.json`, `tests/test_sample.py`. Обсуждения людей написаны заново с выдуманными именами.

## Обязательные тесты

| Тест | Где |
|---|---|
| распаковка данных MAX | `test_unflatten_special_and_cycle`, `test_max_live_shape` |
| канал Telegram без веб-просмотра | `test_tg_without_web_preview` |
| закреп и репост ВК | `test_vk_pinned_is_not_new`, `test_vk_repost_ad_photo_markup` |
| изменившаяся вёрстка, пустой ответ | `test_tg_layout_changed`, `test_max_format_changed`, `test_empty_feed_after_posts_is_an_error` |
| реклама без пометки; объявление, похожее на рекламу | `test_unmarked_ads_are_rejected`, `test_normal_posts_pass_to_right_topic` |
| один пост на трёх площадках | `test_same_post_on_three_platforms` |
| пометка во всех видах тем и при переключении | `test_topic_kind_switches_by_itself`, `test_resident_post_has_no_mark` |
| длинный текст и альбом с пометкой | `test_long_text_never_cuts_the_mark`, `test_photo_and_album_with_mark` |
| фильтр частных лиц и детей | `test_people.py`, `test_private_people_and_children_never_pass` |
| права ролей | `test_roles`, `test_editor_can_edit_but_not_publish` |
| падение посреди отправки, `retry_after` | `test_claim_only_once_and_crash_is_not_repeated`, `test_retry_after_returns_to_queue` |
| ночной режим | `test_night_only_urgent_and_interval` |
| удалённая тема, бот без прав | `test_deleted_topic_returns_post_to_moderator`, `test_bot_without_rights_stops_everything` |
| эмодзи и HTML | `test_html_and_emoji_are_escaped`, `test_nasty_text_does_not_hang` |
| двойное нажатие, два модератора | `test_moderation_card`, `test_two_moderators_one_card` |
