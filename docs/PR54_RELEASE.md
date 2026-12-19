# Выпуск PR54 от принятого PR51+PR52
Production base: c2428c8b301c61112b9bb93f98204fd9c4ffaa65. Точный SHA кандидата находится в release-info.json; исходные байты проверены manifest и tooling-sha256.json. Не переносите в эту папку секреты, базы или резервные копии.

Откройте PowerShell в распакованном комплекте. Каждый следующий запуск читает сохранённое защищённое состояние; не удаляйте его после прерывания.

До окна обновления:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Prepare
```

Prepare проверит production SHA, PostgreSQL, Docker/Linux, административные/backup-подключения и права, исходники/старый код, локальные инструменты и политики паспортов без изменения БД. Используются ранее выбранные приватные backup.env/admin.env. Если прежний каталог Amvera Git не найден, укажите его один раз; программа проверяет remote.

При первом запуске укажите и подтвердите постоянные ID личного manager Андрея и inspector Эльмана, без паролей. Используйте подтверждённые ID существующих учётных записей, а не ФИО/логин. Prepare сам покажет локально список активных manager/inspector с постоянными ID и ФИО; выберите соответствующие две записи и подтвердите их. Имена не используются для автоматического назначения прав и не отправляются в отчёты. Привязка проверяется по роли и активности, сохраняется только в защищённом состоянии. При установленной несовпадающей привязке выпуск блокируется. Prepare также сохранит готовые строки в runtime-writeoff-bindings.env внутри показанного защищённого каталога выпуска. Эти же два ID нужно однократно задать в существующем приложении Amvera как KSU_WRITEOFF_OWNER_ID и KSU_WRITEOFF_EDITOR_ID; проверить KSU_WRITEOFF_ANALYTICS_ENABLED=on (если уже включён — сохранить), остальные настройки и подключения не менять. Не добавлять DSN/пароли заново. Это действие при будущем согласованном внедрении, не сейчас.

В согласованное окно остановите новые записи. Затем:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Backup -WritesPaused
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Upgrade -WritesPaused
```

Backup выполняет свежую копию и независимое восстановление 16 таблиц. Upgrade сохраняет установленные политики PR52 и применяет только необходимые финансовые защиты/привязки; сравнивает целостность данных. Уже применённое с теми же ID не повторяется. Если было прерывание, повторите ту же команду; публикация не происходит автоматически.

Только после отдельного разрешения владельца:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Publish -WritesPaused -ConfirmDeployment
```

Перед отправкой проверяются готовность политик, SHA и актуальность копии. При истечении 60 минут или новых записях повторите Backup с -RefreshBackup; уже успешные этапы без причины не повторяются. После сборки проверьте /api/health: status ok, backend postgresql, build равен release-info.json; вход и открытие реестра. Повторный импорт и полная пользовательская приёмка не требуются. Возобновите записи.

Откат после остановки новых записей — одной командой:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\owner-tools\Invoke-OwnerRelease.ps1 -Action Rollback -WritesPaused -ConfirmDeployment
```

Вернётся предыдущий код, текущие данные PostgreSQL, политики PR52/PR54 и доверенные привязки сохранятся. Новые записи не удаляются, старая БД поверх текущей не восстанавливается. При отмене неопубликованного PR54 также не снимаются политики. Старые состояния выпусков с базой до PR52 сохраняют прежний сценарий отката: не подменяйте ExpectedProductionSha чужим значением.
