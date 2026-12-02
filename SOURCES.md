# Источники и границы реализации

Проверены 2 декабря 2026 года. Код инструмента написан для этой задачи на стандартной
библиотеке Python; сторонний парсер не устанавливается и исходники перечисленных
проектов в комплект не скопированы. Источники использованы для проверки формата и правил.

## Формат FNV и выбор текстовых полей

- [xEdit: заголовки записей, флаги, zlib, XXXX](https://tes5edit.github.io/fopdoc/FalloutNV/Records.html)
- [xEdit: вложенные GRUP](https://tes5edit.github.io/fopdoc/FalloutNV/Groups.html)
- [xEdit: заголовок TES4 и MAST](https://tes5edit.github.io/fopdoc/FalloutNV/Records/TES4.html)
- [Актуальные определения FNV в xEdit](https://github.com/TES5Edit/TES5Edit/blob/dev-4.1.6/Core/wbDefinitionsFNV.pas)
- [WTHR: бинарные сигнатуры 0x00 IAD — 0x05 IAD](https://tes5edit.github.io/fopdoc/FalloutNV/Records/WTHR.html)
- [IMAD: бинарные сигнатуры 0x00 IAD — 0x14 IAD и печатные пары 0x40 — 0x54](https://tes5edit.github.io/fopdoc/FalloutNV/Records/IMAD.html)
- [Каталог сигнатур xEdit](https://github.com/TES5Edit/TES5Edit/blob/dev-4.1.6/Core/wbDefinitionsSignatures.pas)
- [NOTE: строковый и ссылочный варианты TNAM](https://tes5edit.github.io/fopdoc/FalloutNV/Records/NOTE.html)
- [PERK: строковый EPF2 и бинарный EPF3](https://tes5edit.github.io/fopdoc/FalloutNV/Records/PERK.html)
- [QUST](https://tes5edit.github.io/fopdoc/FalloutNV/Records/QUST.html), [INFO](https://tes5edit.github.io/fopdoc/FalloutNV/Records/INFO.html), [TERM](https://tes5edit.github.io/fopdoc/FalloutNV/Records/TERM.html)

Whitelist учитывает тип записи и смысл поля. Флаг `cpTranslate` сам по себе недостаточен:
в частности, экспортируются цели QUST/NNAM, но исключаются редакторские заметки INFO/NAM2.
Редакторский EDID сохраняется в JSON только как контекст и никогда не предлагается к изменению.

Исправление 1.0.2 разрешает документированные непечатные сигнатуры только в соответствующих
подзаписях WTHR/IMAD. `00494144` означает четыре байта `0x00`, `I`, `A`, `D`, а не повреждение
границы поля. В проверенном каталоге xEdit обнаружена 21 непечатная сигнатура, все вида IAD;
FNV использует первые шесть в WTHR и все 21 в IMAD. Чтение не изменяет сигнатуры, ссылки,
параметры погоды или эффекты; эти поля не входят в список переводимых. Проверки размеров,
zlib, XXXX и сохранности оригинальных байтов остаются обязательными.

## Активные плагины и порядок загрузки

В исправлении 1.0.1 для сопоставления обычных записей с повышенным префиксом
используется правило xEdit: индекс меньше числа MAST указывает на соответствующий
master, а индекс не меньше числа MAST — на текущий файл. Сырой FormID не меняется.
Источник: [wbImplementation.pas](https://github.com/TES5Edit/TES5Edit/blob/dev-4.1.6/Core/wbImplementation.pas),
`TwbMainRecord.ComputeFixedFormID` и `TwbFile.FileFileIDtoLoadOrderFileID`.
Случай `02000801` воспроизведён регрессионными тестами; байты пользовательского DLC
не получены. Отдельная семантика зарезервированного диапазона ObjectID ниже `0x800`
этим узким исправлением не расширяется.

- [libloadorder: timestamp-based order](https://github.com/Ortham/libloadorder/blob/master/src/load_order/timestamp_based.rs)
- [libloadorder: master hoisting](https://github.com/Ortham/libloadorder/blob/master/src/load_order/mutable.rs)
- [libloadorder: .nam, пути игры и неявно активные файлы](https://github.com/Ortham/libloadorder/blob/master/src/game_settings.rs)
- [libloadorder: INI](https://github.com/Ortham/libloadorder/blob/master/src/ini.rs)
- [nv-rs: исследование исходного загрузчика FNV](https://github.com/slaterain/nv-rs/blob/main/docs/MODS.md)

Инструмент не изменяет порядок загрузки. Учитывает флаг master, времена файлов,
правило сравнения имён при равных временах, обязательные MAST, `.nam`, native `sTestFile1..10`.
Расширители, меняющие стандартный загрузчик или слияние INI, требуют явных путей/порядка.

## Vortex и существующие русификаторы

- [Vortex: IDeploymentManifest](https://github.com/Nexus-Mods/Vortex/blob/master/src/renderer/src/extensions/mod_management/types/IDeploymentManifest.ts)
- [Vortex: IDeploymentMethod / IDeployedFile](https://github.com/Nexus-Mods/Vortex/blob/master/src/renderer/src/extensions/mod_management/types/IDeploymentMethod.ts)
- [Vortex: activationStore](https://github.com/Nexus-Mods/Vortex/blob/master/src/renderer/src/extensions/mod_management/util/activationStore.ts)

Автоматические исключения могут использовать локальный список пакетов `known_translations.json` и манифест Vortex. Публичный шаблон списка пуст; ручные исключения задаются в `excluded_plugins.txt`. Имена ESP/ESM не угадываются по названиям модов.

## Скрипты и подстановки

- [xEdit: SCDA, SCTX и скриптовые подзаписи](https://tes5edit.github.io/fopdoc/FalloutNV/Records/Subrecords/Script.html)
- [xNVSE: обработка форматных строк](https://github.com/xNVSE/NVSE/blob/master/nvse/nvse/GameAPI.cpp)
- [xNVSE: ScriptUtils](https://github.com/xNVSE/NVSE/blob/master/nvse/nvse/ScriptUtils.cpp)
- [xNVSE: ScriptTokens](https://github.com/xNVSE/NVSE/blob/master/nvse/nvse/ScriptTokens.cpp)
- [GECK Wiki: String Formatting](https://geckwiki.com/index.php/String_Formatting)

SCDA содержит исполняемое представление скрипта, SCTX — исходный текст. Изменение
только SCTX не обеспечивает перевод выполняемого кода. Этот инструмент сохраняет
оба поля побайтно и отдельно сообщает о найденных в исходнике текстовых командах.
Отчёт таких команд эвристический и не доказывает отсутствия других скриптовых строк.

## Реальные проверочные файлы

Для проверки парсера использованы опубликованные файлы автора проекта
[RDMCz/FNVCzFix](https://github.com/RDMCz/FNVCzFix): `ClassicPack.esm` и `FalloutNV_lang.esp`.
Их байты и извлечённый игровой текст в дистрибутив не включены. В тестовом полном
цикле большой ESP помещён в изолированную временную папку, а необходимые master-файлы
заменены минимальными синтетическими заголовками: это проверка инструмента, не запуск игры.
Тестовые игровые файлы не распространяются. Автоматические тесты входят в комплект.
