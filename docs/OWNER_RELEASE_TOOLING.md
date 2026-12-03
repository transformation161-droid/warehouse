# Промышленный выпуск: исправленные owner-tools

Промышленная версия подтверждена владельцем 03.12.2026: `1f484d0a89d93d71f02134008dada42f7197207f` (PR48 + PR49). PG17 и независимый restore 16 бизнес-таблиц успешно проверены владельцем. Эти исправления предназначены для следующего планового выпуска; текущая Amvera и БД в рамках задачи не обновляются.

Вместо длинных вставляемых блоков используется один локальный `Invoke-OwnerRelease.ps1`, который вызывает прежние backup/restore-скрипты. Не изменяются глобальные Git/ExecutionPolicy, секреты, схема БД, флаги, origin или тариф.

## Действия владельца при следующем согласованном выпуске

Скачать **Owner-Release-Tools** из зелёного CI согласованного SHA, распаковать в новую папку. Внутри `app-source`, `owner-tools`, `release-info.json` и README с конкретным SHA. Открыть PowerShell в распакованной папке; нужен Docker Desktop/Linux containers, Git for Windows и прежний приватный backup.env.

Первый запуск: вставить команду Prepare с точным SHA из README комплекта. Для текущего технического PR это только подготовка, не разрешение на внедрение. Публичный driver не может сам начать публикацию после Prepare/Backup/Status.

```powershell
$ReleaseSha = (Get-Content -Raw .\release-info.json | ConvertFrom-Json).source_sha
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Prepare -ExpectedSha $ReleaseSha
```

Команда сверяет manifest и байты, author identity, Git Amvera remote, текущий health/backend, прежний код/конфигурацию, готовит отдельный локальный worktree и image. При отсутствии автора устанавливаются **только локально** Andrey Kiyanov / kiyanish@users.noreply.github.com; корректные эффективные значения сохраняются. Рабочий checkout `C:\KSU\PR46-Delivery` не переключается. Все Git-операции используют per-command `-c core.autocrlf=false -c core.eol=lf`; глобальные значения не меняются. Текст перед хешированием не нормализуется, manifest предыдущей версии не переписывается.

Выбор backup.env делается до дорогих этапов. Подсказывается путь из предыдущего состояния/локальных preferences, в том числе из `%LOCALAPPDATA%\INSTRAKT\Release-47-45\release-state.json`. Сохраняется только путь, не DSN/пароль. Если файл перемещён, диалог открывается в прежней папке; новый путь можно явно указать через `-BackupEnv`.

Завершить текущие отправки на устройствах; не работать до окончания окна. Не удалять черновики. После паузы:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Backup -WritesPaused
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Status
```

Backup запускает read-only preflight PG17/schema4, создаёт свежий dump и независимо восстанавливает его в новую локальную PG. Проверяются SHA256 dump/package/proof, точные имена и fingerprints всех 16 таблиц, отзыв сессий в копии. Корпоративные файлы и отчёты остаются у владельца вне Git. Prepare заранее проверяет Docker и при необходимости загружает известный pinned PG17 image, затем готовит app image. Сами backup/restore используют только предварительно загруженные образы (--pull never). При сетевой ошибке можно отдельно повторить загрузку и затем тот же Prepare:

```powershell
docker pull postgres:17-bookworm@sha256:839fbb5a4942a7758dd93e18b42ea5649807491a0545b5eeeb8f0b8bb11857a5
```

Только после отдельного разрешения на конкретный выпуск и при продолжающейся паузе:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Publish -WritesPaused -ConfirmDeployment
```

Это единственное действие, отправляющее новый код в существующий Git Amvera master. Перед push заново проверяются remote/master и текущий production, manifest/commit, hash/restore/context backup. Через существующее read-only действие verify также сравниваются текущие fingerprints всех 16 таблиц с manifest проверенной копии. Любые записи после snapshot дают PG_BACKUP_NOT_CURRENT и требуют новой копии/restore, без повторения подготовки кода. Проверяется и возраст копии: **не более 60 минут от начала создания**. Истёкшая копия, изменённый env/backup/proof, неполное восстановление или чужой commit не дают разрешения. Копия онлайн согласована, но не гарантирует отсутствия записей после snapshot: `-WritesPaused` подтверждает организационную паузу, скрипт не выдаёт её за серверный maintenance lock. Если работа возобновлялась, обязателен новый Backup с `-RefreshBackup -WritesPaused`.

Publish сообщает об отправке кода, не о подтверждённом старте. В существующей Amvera открыть последнюю сборку/запуск и дождаться успеха. После успешной сборки выполнить read-only smoke:

```powershell
$Expected = (Get-Content -Raw .\release-info.json | ConvertFrom-Json).source_sha
$Origin = 'https://instrakt-ksu-control-kiyanish.msk1.amvera.tech'
$Health = Invoke-RestMethod "$Origin/api/health" -TimeoutSec 20
$Health | Select-Object status,build,backend,offline
if ($Health.status -ne 'ok' -or $Health.build -cne $Expected -or $Health.backend -ne 'postgresql') { throw 'Новая сборка ещё не подтверждена; не повторять push вслепую' }
foreach ($Asset in @('finding_drafts.js','visit_link.js')) {
    if ((Invoke-WebRequest -UseBasicParsing "$Origin/$Asset" -TimeoutSec 20).StatusCode -ne 200) { throw 'Статический модуль недоступен' }
}
```

Сверить offline с сохранённым состоянием (Status), войти и открыть один существующий акт/фото. Полная UI/PWA-приёмка не повторяется. Никаких переменных, ролей и настроек Amvera не менять.

## Продолжение после ошибки или закрытия PowerShell

Состояние и immutable snapshots находятся в `%LOCALAPPDATA%\INSTRAKT\Release-<первые 12 символов SHA>`, preferences указывают последний каталог. Не очищать их и не применять reset/force/prune. Все действия можно повторять в новом окне PowerShell из папки комплекта.

- Prepare повторно проверяет snapshot, предыдущий код и подготовленный commit; не создаёт второй commit и не собирает уже проверенный image.
- Backup проверяет целостность завершённого package и повторно использует его после сбоя restore. Успешный proof с тем же package не восстанавливается ещё раз.
- Незавершённые попытки сохраняются отдельно; повторный restore идёт в новую локальную БД, никогда поверх существующей.
- Устаревший package обновляется действием Backup; успешная подготовка кода/image не повторяется. Изменённые уже подтверждённые файлы требуют явного `-RefreshBackup`, а не молчаливого принятия нового hash.
- Publish повторно не создаёт delivery commit; если предыдущий push уже прошёл, фиксирует этот факт. Другие remote commits не перезаписываются.
- При нескольких release-каталогах можно явно передать `-WorkDirectory`; продолжение другого SHA в том же каталоге запрещено.

Пример намеренного обновления копии:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Backup -WritesPaused -RefreshBackup
```

## Откат только кода

После отдельного разрешения на откат, при паузе в записях:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Rollback -WritesPaused -ConfirmDeployment
```

Сначала сохраняется текущая PG-копия, затем выполняется обычный revert delivery commit. Проверяется точное прежнее дерево кода, push без force. После сбоя push повторный Rollback использует уже созданный revert/сохранённую копию. При чужих remote commits операция прекращается. **Предрелизный backup поверх рабочей БД не восстанавливать**: новые данные, связи и audit сохраняются. Фактический результат deployment/rollback отдельно подтверждается health; отложенная сборка не является поводом для force или повторного reset.

## Диагностика и безопасность

Restore client получает `TMPDIR=/work` и `KSU_PG_RESTORE_DIR=/work`, работает non-root с read-only root, CPU/RAM limits, cap-drop ALL/no-new-privileges; writable только приватные volumes. Не публикуются порты. На Windows остаются owner-only ACL; для CI PowerShell/Linux эквивалент — mode0700. При ошибке останавливается только созданный локальный PG, volumes остаются для диагностики.

Безопасные коды: PG_TEMP_UNAVAILABLE (errno + указание TMPDIR), PG_TOOL_UNAVAILABLE, PG_TOOL_DISK_FULL/TLS/AUTH/PERMISSION/CONNECT/EXIT; PG_BACKUP_NOT_CURRENT — данные изменились после snapshot. Нативный stderr классифицируется, но не печатается; общий CLI выводит тип/errno, не непроверенный текст исключения. Driver показывает действие/этап и код, сохраняя состояние. Пароли, DSN, dump и stderr с данными не публикуются в CI/чат.

## Границы автоматической приёмки

Windows job выполняет настоящий Windows PowerShell 5 и Git с изолированной тестовой global-конфигурацией: autocrlf=true, LF/CRLF/binary, author missing/present, реальная ошибка Git hook и повтор, загрузка checkpoint из файла, обычный push/revert в **локальный bare Git**. Возобновление dump/restore там проверяется явно обозначенной fault injection, не выдаётся за Docker restore.

Linux job запускает настоящие PowerShell-скрипты и защищённые Docker/PG17: воспроизведение temp-ошибки, dump, отдельный restore и 16 fingerprints; реальная новая запись после backup блокирует read-only проверку актуальности. Только backup test-client направляется в сеть disposable source-container; синтетическим входным файлам в приватных каталогах задаётся читаемый контейнерным UID режим для Linux bind-mount (это не изменение Windows ACL инструмента); реальная Amvera недоступна/не используется. Это **не native Windows Docker Desktop** и не промышленное внедрение. Отдельно проверяются Python safe diagnostics и сохранение байтов бизнес-кода/UI/SQL. Полную повторную пользовательскую приёмку инструменты не назначают.

## Аудит остальных read-only сценариев

Проверка исходников (не отдельная runtime-приёмка этих исторических инструментов):
- Invoke-ManagedPostgres.ps1 уже задавал TMPDIR=/work и приватный work volume; сохранено.
- Prepare-OwnerRelease.ps1, New-Offline-Backup.ps1, Invoke-OwnerBackup.ps1, Prepare-Offline-Staging.ps1: read-only клиенты/приложения имеют отдельный writable /tmp tmpfs.
- Start-Writeoff-Preview.ps1 и tests/writeoff_demo_container.py: writable /tmp tmpfs 2GiB, без изменений.
- Test-InventoryMigration.ps1 запускает SQL-checker без временных файлов (только validate_schema/SQL); PG native dump/restore там не вызываются.
- Restore-Postgres.ps1 использует writable root; это прежний локальный сценарий, не причина текущего read-only дефекта.
- Контейнерные managed/production acceptance helpers уже задают /tmp tmpfs. Здесь фактически исполнен новый независимый restore через исправленный owner-script, остальные перечисленные пути не заявляются повторно пройденными.

Исторический тест transport-preservation сравнивал UI с PR38; принятые PR41/46/48/49 закономерно отличаются. В новом CI эту устаревшую проверку заменяет побайтная проверка всего business/UI/SQL/runtime/config против актуального production 1f484d. Остальные транспортные security-тесты сохраняются.
