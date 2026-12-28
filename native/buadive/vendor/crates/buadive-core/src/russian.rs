//! Russian command phrases, mapped onto the English ones the local matchers already know.
//!
//! Every function ignores text without Cyrillic, so English input takes the same path as before.
//! Only matchers use the result. The model always receives the user's own words.

/// Phrases that mean the same thing as a whole utterance.
/// A bare "отмени" is not a hard cancel: it is also how "отмени последнее действие" (undo) starts.
const PHRASES: &[(&str, &[&str])] = &[
    ("stop", &["стоп", "стой", "хватит", "остановись", "прекрати"]),
    ("cancel", &["отмена"]),
    ("stop everything", &["останови все", "отмени все", "отмена всего"]),
    ("wait", &["подожди", "погоди", "постой", "секунду", "минутку", "подожди секунду", "подожди минутку"]),
    ("scratch that", &["отмени", "отмени это", "забудь", "забудь это", "забудь об этом", "забудь про это"]),
    ("never mind", &["не надо", "не нужно", "проехали", "неважно"]),
    ("cancel previous task", &["отмени предыдущую задачу", "отмени прошлую задачу", "забудь предыдущую задачу"]),
    ("cancel first task", &["отмени первую задачу", "забудь первую задачу"]),
    ("continue", &["продолжай", "продолжи", "дальше"]),
    ("yes", &["да", "ага", "да пожалуйста"]),
    ("no", &["нет"]),
    ("okay", &["хорошо", "ладно", "окей", "ок"]),
    ("go back", &["назад", "вернись", "вернись назад", "на предыдущую страницу"]),
    ("go forward", &["вперед"]),
    ("refresh page", &["обнови", "обнови страницу", "перезагрузи страницу"]),
    ("close tab", &["закрой вкладку", "закрой эту вкладку"]),
    ("new tab", &["новая вкладка", "открой новую вкладку"]),
    ("next tab", &["следующая вкладка", "переключись на следующую вкладку"]),
    ("previous tab", &["предыдущая вкладка", "переключись на предыдущую вкладку"]),
    ("reopen closed tab", &["верни вкладку", "верни закрытую вкладку", "открой закрытую вкладку"]),
    ("undo", &["отмени действие", "отмени последнее действие", "отмени изменение", "верни как было"]),
    ("redo", &["повтори действие", "верни действие"]),
    ("copy", &["копируй", "скопируй", "скопируй это"]),
    ("paste", &["вставь", "вставь это", "вставь сюда"]),
    ("cut", &["вырежи", "вырежи это"]),
    ("select all", &["выдели все", "выбери все"]),
    ("save", &["сохрани", "сохрани это", "сохрани файл"]),
    ("zoom in", &["увеличь масштаб", "приблизь"]),
    ("zoom out", &["уменьши масштаб", "отдали"]),
    ("reset zoom", &["сбрось масштаб", "обычный масштаб"]),
    ("find on page", &["поиск на странице", "найди на странице"]),
    ("press enter", &["нажми энтер", "нажми enter", "нажми ввод"]),
    ("press escape", &["нажми эскейп", "нажми escape", "сними выделение"]),
    ("volume up", &["громче", "сделай громче", "прибавь громкость", "увеличь громкость"]),
    ("volume down", &["тише", "сделай тише", "убавь громкость", "уменьши громкость"]),
    ("next track", &["следующий трек", "следующая песня", "включи следующую песню"]),
    ("previous track", &["предыдущий трек", "предыдущая песня", "включи предыдущую песню"]),
    ("minimize window", &["сверни окно", "сверни это окно"]),
    ("maximize window", &["разверни окно", "разверни это окно", "окно на весь экран"]),
    ("page down", &["страница вниз", "на страницу вниз"]),
    ("page up", &["страница вверх", "на страницу вверх"]),
];

const SCROLL_VERBS: &[&str] = &[
    "прокрути", "прокрутим", "прокрутить", "покрути", "крути", "листай", "пролистай", "полистай", "скролль",
];

const SCROLL: &[(&str, &[&str])] = &[
    ("scroll down", &["вниз", "еще вниз", "вниз еще", "дальше", "ниже"]),
    ("scroll down a bit", &["немного вниз", "чуть вниз", "вниз немного", "чуть ниже", "немного ниже"]),
    ("scroll up", &["вверх", "наверх", "еще вверх", "вверх еще", "выше"]),
    ("scroll up a bit", &["немного вверх", "чуть вверх", "вверх немного", "чуть выше", "немного выше"]),
    ("scroll left", &["влево"]),
    ("scroll right", &["вправо"]),
    ("scroll to the top", &["в начало", "в самое начало", "в самый верх", "до начала"]),
    ("scroll to the bottom", &["в конец", "в самый конец", "в самый низ", "до конца"]),
];

const OPEN_VERBS: &[&str] = &[
    "открой", "откройте", "открыть", "запусти", "запустите", "запустить", "зайди в", "зайди на", "перейди в", "перейди на",
];

const RETURN_VERBS: &[&str] = &[
    "вернись в", "вернись на", "вернись к", "переключись на", "переключись в",
];

const TARGETS: &[(&str, &[&str])] = &[
    ("calculator", &["калькулятор"]),
    ("notepad", &["блокнот"]),
    ("explorer", &["проводник"]),
    ("settings", &["настройки", "параметры", "настройки windows", "параметры windows"]),
    ("terminal", &["терминал"]),
    ("paint", &["пейнт"]),
    ("blender", &["блендер"]),
    ("spotify", &["спотифай"]),
    ("discord", &["дискорд"]),
    ("browser", &["браузер"]),
    ("downloads", &["загрузки", "папку загрузки"]),
    ("documents", &["документы", "папку документы"]),
    ("desktop", &["рабочий стол"]),
    // "открой видео" usually goes on: "... про котов". Require the word "folder" here.
    ("pictures", &["папку изображения", "папку картинки"]),
    ("videos", &["папку видео"]),
    ("music", &["папку музыка", "папку музыку"]),
    ("youtube", &["ютуб", "ютьюб"]),
    ("google", &["гугл"]),
    ("google docs", &["гугл документы", "гугл докс"]),
    ("google sheets", &["гугл таблицы"]),
    ("google slides", &["гугл презентации"]),
    ("google drive", &["гугл диск"]),
    ("google calendar", &["гугл календарь"]),
    ("google maps", &["гугл карты"]),
    ("gmail", &["джимейл"]),
    ("github", &["гитхаб"]),
    ("whatsapp", &["ватсап", "вотсап", "вацап"]),
    ("wikipedia", &["википедию"]),
];

/// Openings that decide how the rest of the sentence relates to the running task. Longer ones first.
const LEADS: &[(&str, &str)] = &[
    ("пока это загружается", "while that loads"),
    ("пока загружается", "while that loads"),
    ("пока это грузится", "while that loads"),
    ("пока грузится", "while that loads"),
    ("тем временем", "in the meantime"),
    ("после этого", "and then"),
    ("а потом", "and then"),
    ("и потом", "and then"),
    ("а затем", "and then"),
    ("потом", "then"),
    ("затем", "then"),
    ("нет, подожди", "no, wait"),
    ("нет подожди", "no wait"),
    ("подожди", "wait"),
    ("погоди", "wait"),
    ("постой", "wait"),
    ("на самом деле", "actually"),
    ("забудь об этом", "scratch that"),
    ("забудь про это", "scratch that"),
    ("забудь это", "scratch that"),
    ("отмени это", "scratch that"),
    ("отмени", "cancel"),
    ("забудь", "forget"),
    // "не надо закрывать окно" must never turn into "never mind, close the window".
    ("не надо", "don't"),
    ("не нужно", "don't"),
    ("не делай", "don't do"),
    ("я имел в виду", "i meant"),
    ("я имела в виду", "i meant"),
    ("я имею в виду", "i mean"),
    ("сделай его", "make it"),
    ("сделай ее", "make it"),
    ("сделай это", "make it"),
    ("сделай их", "make it"),
    ("измени", "change the"),
    ("поменяй", "change the"),
    ("используй", "use"),
    ("теперь", "now"),
    ("вместо этого", "instead"),
    ("также", "also"),
    ("еще", "also"),
    ("и", "and"),
    ("но", "but"),
    ("с", "with"),
    ("нет", "no"),
];

const FILLERS: &[&str] = &[
    "ну", "э", "ээ", "эээ", "эм", "эмм", "мм", "ммм", "хм", "так", "вот", "слушай", "пожалуйста", "короче", "типа",
    "значит", "окей", "ок", "давай", "можешь", "мог", "могла", "бы", "ты", "мне", "можно",
];

const WEAK_WORDS: &[&str] = &[
    "а", "и", "в", "во", "на", "к", "с", "по", "я", "хочу", "чтобы", "это", "этот", "эту", "как", "же", "там", "тут",
];

const BARE_VERBS: &[&str] = &[
    "открой", "откройте", "запусти", "закрой", "нарисуй", "создай", "построй", "добавь", "нажми", "кликни", "напиши",
    "напечатай", "введи", "найди", "поищи", "включи", "поставь", "покажи", "посмотри", "прокрути", "перетащи",
    "скопируй", "вставь", "отправь", "сделай", "перейди", "зайди", "выдели", "вернись", "переключись",
];

fn has_cyrillic(s: &str) -> bool {
    s.chars().any(|c| matches!(c, '\u{0400}'..='\u{04FF}'))
}

fn normalize(s: &str) -> String {
    s.trim()
        .trim_end_matches(['.', '!', '?', ',', '…'])
        .to_lowercase()
        .replace('ё', "е")
}

/// `rest` of `text` after the whole word or phrase `prefix`.
fn after<'a>(text: &'a str, prefix: &str) -> Option<&'a str> {
    text.strip_prefix(prefix)
        .filter(|rest| !rest.starts_with(char::is_alphanumeric))
}

fn without_fillers(mut text: &str) -> &str {
    while let Some(rest) = FILLERS.iter().find_map(|f| after(text, f)) {
        let rest = rest.trim_start_matches([' ', ',', '.', '-']);
        if rest.is_empty() {
            break;
        }
        text = rest;
    }
    text.strip_suffix(" пожалуйста").unwrap_or(text).trim_end_matches([' ', ','])
}

fn lookup(table: &[(&'static str, &[&str])], text: &str) -> Option<&'static str> {
    table.iter().find(|(_, forms)| forms.contains(&text)).map(|(english, _)| *english)
}

fn target(text: &str) -> Option<String> {
    let text = text.trim();
    if let Some(known) = lookup(TARGETS, text) {
        return Some(known.into());
    }
    let name = ["приложение ", "программу ", "сайт "]
        .iter()
        .find_map(|p| text.strip_prefix(p))
        .unwrap_or(text);
    // Speech recognition writes most brands in Latin letters. Leave URLs alone: their case matters.
    (!name.is_empty() && name.is_ascii() && !name.contains("://"))
        .then(|| name.to_owned())
        .or_else(|| lookup(TARGETS, name).map(Into::into))
}

/// The English command for a complete Russian one: "Открой, пожалуйста, калькулятор." -> "open calculator".
/// `None` when the text is not Russian or not a known command.
pub fn command(raw: &str) -> Option<String> {
    if !has_cyrillic(raw) {
        return None;
    }
    let clean = normalize(raw).replace(", пожалуйста,", "").replace(" пожалуйста ", " ");
    // "Окей" and "давай" are fillers in front of a command and answers on their own.
    if let Some(english) = lookup(PHRASES, &clean) {
        return Some(english.into());
    }
    let text = without_fillers(&clean);
    if let Some(english) = lookup(PHRASES, text) {
        return Some(english.into());
    }
    if let Some(rest) = SCROLL_VERBS.iter().find_map(|v| after(text, v)) {
        let rest = rest.trim();
        let rest = rest.strip_prefix("страницу ").unwrap_or(rest);
        return lookup(SCROLL, rest).map(Into::into);
    }
    if let Some(rest) = RETURN_VERBS.iter().find_map(|v| after(text, v)) {
        return target(rest).map(|t| format!("go back to {t}"));
    }
    let rest = OPEN_VERBS.iter().find_map(|v| after(text, v))?.trim_start();
    let rest = rest.strip_prefix("мне ").unwrap_or(rest);
    target(rest).map(|t| format!("open {t}"))
}

/// Translate only the opening of a longer sentence: "сделай её красной" -> "make it красной".
pub fn lead(raw: &str) -> Option<String> {
    if !has_cyrillic(raw) {
        return None;
    }
    let clean = normalize(raw);
    let text = without_fillers(&clean);
    let (rest, english) = LEADS.iter().find_map(|(ru, en)| after(text, ru).map(|rest| (rest, *en)))?;
    // "и открой ..." starts another task, "и добавь ..." refines this one.
    if matches!(english, "and" | "also") {
        if let Some(tail) = OPEN_VERBS.iter().find_map(|v| after(rest.trim_start(), v)) {
            return Some(format!("{english} open{tail}"));
        }
    }
    Some(format!("{english}{rest}"))
}

/// The command, or failing that the sentence with a translated opening.
pub fn interpret(raw: &str) -> Option<String> {
    command(raw).or_else(|| lead(raw))
}

/// Words that carry no request of their own.
pub fn is_filler(word: &str) -> bool {
    let word = normalize(word);
    FILLERS.contains(&word.as_str()) || WEAK_WORDS.contains(&word.as_str())
}

/// Verbs that need an object before there is anything to do.
pub fn is_bare_verb(word: &str) -> bool {
    BARE_VERBS.contains(&normalize(word).as_str())
}

/// The speaker paused before naming the object.
pub fn is_unfinished(text: &str) -> bool {
    text.split_whitespace().next_back().is_some_and(is_bare_verb) && command(text).is_none()
}

/// "Открой настройки" may continue with "... браузера". Wait for the end of the phrase.
pub fn may_continue(raw: &str) -> bool {
    has_cyrillic(raw)
        && command(raw).is_some_and(|c| {
            ["settings", "documents", "downloads", "desktop"].iter().any(|t| c.ends_with(t))
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn complete_commands_map_to_known_english_ones() {
        for (ru, en) in [
            ("Стоп.", "stop"),
            ("Ну, хватит!", "stop"),
            ("Отмена", "cancel"),
            ("Открой калькулятор.", "open calculator"),
            ("Открой, пожалуйста, калькулятор", "open calculator"),
            ("Открой калькулятор, пожалуйста.", "open calculator"),
            ("Слушай, можешь открыть Ютуб?", "open youtube"),
            ("Открой YouTube.", "open youtube"),
            ("Запусти Visual Studio Code", "open visual studio code"),
            ("Перейди на habr.com", "open habr.com"),
            ("Открой папку загрузки", "open downloads"),
            ("Прокрути вниз.", "scroll down"),
            ("Прокрутим вниз.", "scroll down"),
            ("Прокрути ещё вниз", "scroll down"),
            ("Прокрути страницу в самый низ", "scroll to the bottom"),
            ("Вернись в YouTube", "go back to youtube"),
            ("Отмени последнее действие", "undo"),
            ("Закрой вкладку", "close tab"),
        ] {
            assert_eq!(command(ru).as_deref(), Some(en), "{ru}");
        }
    }

    #[test]
    fn everything_else_is_left_to_the_model() {
        for text in [
            "stop",
            "open calculator",
            "",
            "Нарисуй дом с красной крышей",
            "Открой видео про котов",
            "Открой настройки браузера",
            "Открой ютуб и найди урок по гитаре",
            "Открой https://example.com/Path",
            "Стопка книг",
            "Закрой это окно",
        ] {
            assert_eq!(command(text), None, "{text}");
        }
    }

    #[test]
    fn openings_keep_the_rest_of_the_sentence() {
        for (ru, en) in [
            ("Сделай её красной", "make it красной"),
            ("И добавь трубу", "and добавь трубу"),
            ("И открой YouTube", "and open youtube"),
            ("Забудь это, открой Paint", "scratch that, открой paint"),
            ("Не надо закрывать окно", "don't закрывать окно"),
            ("Подожди, не то", "wait, не то"),
            ("А потом открой почту", "and then открой почту"),
        ] {
            assert_eq!(lead(ru).as_deref(), Some(en), "{ru}");
        }
        assert_eq!(lead("Игра началась"), None);
        assert_eq!(lead("make it red"), None);
    }

    #[test]
    fn matching_is_far_below_one_audio_frame() {
        let text = "Слушай, нарисуй большой дом с красной крышей и двумя окнами";
        let start = std::time::Instant::now();
        for _ in 0..1_000 {
            assert!(interpret(std::hint::black_box(text)).is_none());
        }
        let each = start.elapsed() / 1_000;
        println!("interpret: {each:?} per call");
        // One microphone frame is 32 ms.
        assert!(each < std::time::Duration::from_millis(1), "{each:?}");
    }

    #[test]
    fn incomplete_speech_waits_for_its_object() {
        assert!(is_filler("Ну,") && is_filler("эм") && !is_filler("калькулятор") && !is_filler("um"));
        assert!(is_unfinished("Можешь нарисовать... нарисуй") && is_unfinished("Открой"));
        assert!(!is_unfinished("Скопируй") && !is_unfinished("Нарисуй дом"));
        assert!(may_continue("Открой настройки.") && !may_continue("Открой калькулятор."));
        assert!(!may_continue("open settings"));
    }
}
