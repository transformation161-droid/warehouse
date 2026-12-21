# Обновление после опубликованного PR54
База dbfd96bd565c0f1311dcfe2ff446503cb03a1cf2. Точный кандидат — release-info.json. Комплект подготовлен автономно от недоступной инфраструктуры Amvera. Во время разработки health отвечал 503; владелец подтвердил сбой размещения контейнера Kubernetes и разрешил продолжать от принятого PR54. Фактический health не объявляется проверенным: после восстановления Amvera обязательный Prepare подтверждает build перед промышленным окном, Publish повторно проверяет его перед отправкой. До этого публикация заблокирована. Рабочую БД здесь не тестируют.

В распакованной папке откройте PowerShell. Используйте существующие приватные backup.env/admin.env, Git и Docker.
```powershell
$t = (Resolve-Path .\owner-tools\Invoke-OwnerRelease.ps1).Path
powershell -NoProfile -ExecutionPolicy Bypass -File $t -Action Prepare
```

Установленные доверенные ID считываются приватно из PostgreSQL и проверяются по активным ролям; повторный ввод при совпадении не нужен. Конфигурацию Amvera, подключения и RLS не менять. Для этой доработки новые таблицы, индексы и обновление финансовых политик не требуются.

В согласованное остановленное окно:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $t -Action Backup -WritesPaused
```

Копия должна пройти независимое восстановление 16 таблиц. При истечении срока или изменении данных Backup повторяется с -RefreshBackup; остальное успешное без причины не повторять. Upgrade для уже принятых совпадающих политик не требуется: Publish проверяет их, не меняя.

Только после отдельного согласования:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $t -Action Publish -WritesPaused -ConfirmDeployment
```

После сборки /api/health: status ok, backend postgresql, build равен source_sha из release-info.json. Проверить вход и открытие ведомости; полная повторная приёмка не нужна. Возобновить записи. Прерывание — повтор той же команды с сохранённым состоянием, без удаления каталогов.

Откат после остановки новых записей:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Rollback -WritesPaused -ConfirmDeployment
```

Возвращается код PR54. Текущая PostgreSQL, все новые записи, политики PR52/PR54 и доверенные привязки сохраняются. Старый backup поверх новой базы не восстанавливается. Merge/deploy агентом не выполняются.
