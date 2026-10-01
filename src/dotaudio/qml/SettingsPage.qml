import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "Theme.js" as Theme

// Страница настроек: устройства, Live, субтитры зала, горячие клавиши.
Item {
    readonly property bool setupAlive: setup !== null && setup !== undefined
    readonly property bool setupVisible: setupAlive && Boolean(setup.visible)
    readonly property bool setupBusy: setupAlive && Boolean(setup.busy)
    readonly property var cudaGpuOptions: {
        var result = [{ label: "Авто · подходящая CUDA-карта", index: -1 }]
        var cards = (bridge.hardware && bridge.hardware.gpus) || []
        for (var i = 0; i < cards.length; ++i) {
            var card = cards[i] || {}
            var vendor = String(card.vendor || "").toLowerCase()
            if (vendor !== "nvidia" || Boolean(card.integrated))
                continue
            var memory = card.vramGb !== null && card.vramGb !== undefined
                         ? (" · " + card.vramGb + " ГБ") : ""
            result.push({ label: String(card.name || ("NVIDIA GPU " + (card.index + 1))) + memory,
                         index: Number(card.index) })
        }
        return result
    }

    Flickable {
        id: settingsFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: settingsColumn.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
        Keys.onUpPressed: contentY = Math.max(0, contentY - 72)
        Keys.onDownPressed: contentY = Math.min(Math.max(0, contentHeight - height), contentY + 72)
        Keys.onPressed: function (event) {
            if (event.key === Qt.Key_PageDown) {
                contentY = Math.min(Math.max(0, contentHeight - height), contentY + height * 0.8)
                event.accepted = true
            } else if (event.key === Qt.Key_PageUp) {
                contentY = Math.max(0, contentY - height * 0.8)
                event.accepted = true
            }
        }
        ColumnLayout {
            id: settingsColumn
            width: parent.width
            spacing: Theme.gapMd
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: setupBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: setupBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label {
                        text: "Автонастройка"
                        color: Theme.text
                        font.pixelSize: Theme.fsTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "Опрос устройства, выбор моделей и фоновая загрузка рекомендованных файлов."
                        color: Theme.muted
                        font.pixelSize: Theme.fsLabel
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        PillButton {
                            text: setupVisible ? "Идёт настройка…" : "Запустить снова"
                            primary: !setupVisible
                            enabled: !setupBusy && !(bridge && bridge.recording) && !(bridge && bridge.busy)
                            onClicked: if (setup) setup.reopen()
                        }
                        Label {
                            text: (bridge && bridge.settings && Boolean(bridge.settings.setup_completed))
                                  ? "Уже проходили" : "Ещё не завершена"
                            color: Theme.faint
                            font.pixelSize: Theme.fsSmall
                        }
                        Item { Layout.fillWidth: true }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: doctorBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: doctorBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label {
                        text: "Анализ и ошибки"
                        color: Theme.text
                        font.pixelSize: Theme.fsTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "Тестовые проверки Whisper, кеша модели, CUDA/float16, чтения файлов. Если расшифровка молчит - сначала эта кнопка. Отчёт можно скопировать и прислать."
                        color: Theme.muted
                        font.pixelSize: Theme.fsLabel
                        wrapMode: Text.Wrap
                    }
                    DoctorPanel {
                        Layout.fillWidth: true
                        doctor: bridge.transcriptDoctor || ({})
                        running: String((bridge.transcriptDoctor || {}).phase || "") === "running"
                                 || Boolean(bridge && bridge.busy)
                        showTitle: false
                        setup: setup
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: updateBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: updateBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label {
                        text: "Обновления"
                        color: Theme.text
                        font.pixelSize: Theme.fsTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "Синхронизация с веткой main через git (fetch и reset --hard). История и модели в папке данных не трогаются. Локальные правки в клоне при обновлении сбрасываются."
                        color: Theme.muted
                        font.pixelSize: Theme.fsLabel
                        wrapMode: Text.Wrap
                    }
                    Label {
                        Layout.fillWidth: true
                        text: {
                            var u = bridge && bridge.updateStatus ? bridge.updateStatus : ({})
                            var ver = u.appVersion ? ("v" + u.appVersion) : ""
                            var cur = u.current ? String(u.current).slice(0, 7) : ""
                            var tip = u.remoteTip ? String(u.remoteTip).slice(0, 7) : ""
                            if (u.message)
                                return (ver ? (ver + " · ") : "") + u.message
                            if (ver || cur)
                                return (ver ? ver : "DotAudio") + (cur ? (" · " + cur + (tip && tip !== cur ? (" → " + tip) : "")) : "")
                            return "Проверка ещё не запускалась"
                        }
                        color: Theme.text
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    ToggleSwitch {
                        text: "Проверять при запуске"
                        checked: Boolean(bridge.settings.update_check_enabled)
                        onToggled: bridge.setSetting("update_check_enabled", checked)
                    }
                    ToggleSwitch {
                        text: "Показывать уведомление о новой версии"
                        checked: Boolean(bridge.settings.update_auto_prompt)
                        onToggled: bridge.setSetting("update_auto_prompt", checked)
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        PillButton {
                            text: (bridge && bridge.updateStatus && bridge.updateStatus.busy) ? "Работаем…" : "Проверить"
                            enabled: !(bridge && bridge.updateStatus && bridge.updateStatus.busy)
                            onClicked: bridge.checkForUpdate()
                        }
                        PillButton {
                            text: (bridge && bridge.updateStatus && bridge.updateStatus.needsConfirmDirty)
                                  ? "Сбросить правки и обновить"
                                  : "Обновить"
                            primary: true
                            enabled: !(bridge && bridge.updateStatus && bridge.updateStatus.busy)
                                     && !(bridge && bridge.recording)
                                     && !(bridge && bridge.busy)
                                     && (Boolean(bridge.updateAvailable)
                                         || Boolean(bridge.updateStatus && bridge.updateStatus.needsConfirmDirty)
                                         || Boolean(bridge.updateStatus && bridge.updateStatus.supported))
                            onClicked: {
                                if (bridge.updateStatus && bridge.updateStatus.needsConfirmDirty)
                                    bridge.confirmApplyUpdate()
                                else
                                    bridge.applyUpdate()
                            }
                        }
                        PillButton {
                            text: "Перезапустить"
                            visible: Boolean(bridge && bridge.updateStatus && bridge.updateStatus.restartRequired)
                            enabled: !(bridge && bridge.updateStatus && bridge.updateStatus.busy)
                            onClicked: bridge.restartAfterUpdate()
                        }
                        PillButton {
                            text: "Отмена"
                            visible: Boolean(bridge && bridge.updateStatus && bridge.updateStatus.busy)
                            onClicked: bridge.cancelUpdate()
                        }
                        Item { Layout.fillWidth: true }
                    }
                    Label {
                        visible: Boolean(bridge && bridge.updateStatus && bridge.updateStatus.dirty)
                                 && !Boolean(bridge.updateStatus.needsConfirmDirty)
                        Layout.fillWidth: true
                        text: "В клоне есть локальные изменения. Обновление их сотрёт - появится кнопка подтверждения."
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                        wrapMode: Text.Wrap
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: computeBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: computeBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Вычисления Whisper"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: {
                            var label = bridge.hardware.compute_label || "Определяем…"
                            var tip = bridge.hardware.computeHint || ""
                            return "Сейчас: " + label + (tip.length ? ". " + tip : "")
                        }
                        color: Theme.muted
                        font.pixelSize: Theme.fsLabel
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        PillButton {
                            text: "Авто"
                            primary: String(bridge.settings.device) === "auto"
                            enabled: !bridge.gpuSetup.busy && !bridge.recording
                            onClicked: bridge.selectComputeDevice("auto")
                            ToolTip.visible: hovered
                            ToolTip.text: "CUDA если доступна, иначе CPU"
                        }
                        PillButton {
                            text: "Процессор"
                            primary: String(bridge.settings.device) === "cpu"
                            enabled: !bridge.gpuSetup.busy && !bridge.recording
                            onClicked: bridge.selectComputeDevice("cpu")
                        }
                        PillButton {
                            text: "Видеокарта"
                            primary: String(bridge.settings.device) === "cuda"
                            enabled: !bridge.gpuSetup.busy && !bridge.recording
                            onClicked: bridge.selectComputeDevice("cuda")
                            ToolTip.visible: hovered
                            ToolTip.text: Boolean(bridge.hardware.cudaReady)
                                          ? "Использовать CUDA"
                                          : "Скачает CUDA runtime и подготовит модель"
                        }
                        Item { Layout.fillWidth: true }
                        Label {
                            text: bridge.hardware.gpuLabel || ""
                            color: Theme.faint
                            font.pixelSize: Theme.fsSmall
                            font.family: Theme.monoFamily
                        }
                    }
                    RowLayout {
                        visible: cudaGpuOptions.length > 1
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        Label {
                            text: "CUDA-устройство"
                            color: Theme.muted
                            font.pixelSize: Theme.fsLabel
                        }
                        Dropdown {
                            Layout.preferredWidth: 330
                            Layout.maximumWidth: 430
                            model: cudaGpuOptions
                            textRole: "label"
                            currentIndex: {
                                var selected = bridge.settings.device_index
                                if (selected === null || selected === undefined || Number(selected) < 0)
                                    return 0
                                for (var i = 1; i < cudaGpuOptions.length; ++i) {
                                    if (Number(cudaGpuOptions[i].index) === Number(selected))
                                        return i
                                }
                                return 0
                            }
                            enabled: !bridge.gpuSetup.busy && !bridge.recording
                            onActivated: bridge.selectGpuDevice(Number(cudaGpuOptions[index].index))
                        }
                        Label {
                            Layout.fillWidth: true
                            text: "Индекс передаётся непосредственно faster-whisper/CUDA"
                            color: Theme.faint
                            font.pixelSize: Theme.fsMicro
                            wrapMode: Text.Wrap
                        }
                    }
                    Rectangle {
                        id: gpuProgressBar
                        visible: bridge.gpuSetup.busy || (Number(bridge.gpuSetup.percent) > 0 && String(bridge.gpuSetup.phase) !== "idle")
                        Layout.fillWidth: true
                        height: 6
                        radius: 3
                        color: Theme.fill
                        Rectangle {
                            width: parent.width * Math.max(0, Math.min(1, Number(bridge.gpuSetup.percent) / 100))
                            height: parent.height
                            radius: 3
                            color: Theme.text
                            visible: Number(bridge.gpuSetup.percent) >= 0
                            Behavior on width { NumberAnimation { duration: Theme.baseMs } }
                        }
                        Rectangle {
                            id: gpuIndeterminate
                            width: parent.width * 0.24
                            height: parent.height
                            radius: 3
                            color: Theme.text
                            visible: bridge.gpuSetup.busy && Number(bridge.gpuSetup.percent) < 0
                            SequentialAnimation on x {
                                running: gpuIndeterminate.visible
                                loops: Animation.Infinite
                                NumberAnimation {
                                    from: 0
                                    to: Math.max(0, gpuProgressBar.width - gpuIndeterminate.width)
                                    duration: 900
                                    easing.type: Easing.InOutQuad
                                }
                                NumberAnimation {
                                    from: Math.max(0, gpuProgressBar.width - gpuIndeterminate.width)
                                    to: 0
                                    duration: 900
                                    easing.type: Easing.InOutQuad
                                }
                            }
                        }
                    }
                    Label {
                        visible: bridge.gpuSetup.busy || String(bridge.gpuSetup.error || "").length > 0
                        Layout.fillWidth: true
                        text: {
                            if (bridge.gpuSetup.busy && Number(bridge.gpuSetup.percent) < 0)
                                return "Инициализация · процент загрузки недоступен · " + String(bridge.gpuSetup.message || "")
                            if (bridge.gpuSetup.busy)
                                return Math.round(Number(bridge.gpuSetup.percent || 0)) + "% · " + String(bridge.gpuSetup.message || "")
                            return String(bridge.gpuSetup.error || bridge.gpuSetup.message || "")
                        }
                        color: Theme.faint
                        font.pixelSize: Theme.fsSmall
                        font.family: Theme.monoFamily
                        wrapMode: Text.Wrap
                    }
                    ColumnLayout {
                        visible: String(bridge.hardware.computeAdvice) === "needs_runtime" && !bridge.gpuSetup.busy
                        Layout.fillWidth: true
                        spacing: 2
                        Repeater {
                            model: bridge.hardware.manualSteps || []
                            delegate: Label {
                                required property var modelData
                                Layout.fillWidth: true
                                text: "· " + modelData
                                color: Theme.faint
                                font.pixelSize: Theme.fsSmall
                                wrapMode: Text.Wrap
                            }
                        }
                        RowLayout {
                            spacing: Theme.gapSm
                            PillButton { text: "Настроить GPU"; primary: true; onClicked: bridge.setupGpu() }
                            PillButton { text: "Инструкция"; onClicked: bridge.openCudaHelp() }
                            PillButton { text: "Команда pip"; onClicked: bridge.copyCudaInstallCommand() }
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: dictEngineBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: dictEngineBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Движок распознавания Live"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text { Layout.fillWidth: true; text: "Vosk - лёгкая потоковая Kaldi-модель для слабого CPU. Whisper - точнее, но заметно тяжелее. Диктовка и медиа всегда на Whisper."; color: Theme.muted; font.pixelSize: Theme.fsLabel; wrapMode: Text.Wrap }
                    RowLayout {
                        Layout.fillWidth: true
                        PillButton { text: "Vosk"; primary: String(bridge.settings.live_engine) === "vosk"; onClicked: bridge.setSetting("live_engine", "vosk") }
                        PillButton { text: "Whisper"; primary: String(bridge.settings.live_engine) !== "vosk"; onClicked: bridge.setSetting("live_engine", "whisper") }
                        Item { Layout.fillWidth: true }
                        Label { text: bridge.liveModelText; color: Theme.faint; font.pixelSize: Theme.fsSmall }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: String(bridge.settings.live_engine) === "vosk"
                        Label { text: "Модель vosk"; color: Theme.muted; font.pixelSize: Theme.fsLabel; Layout.fillWidth: true }
                        PillButton { text: "Малая (~44 МБ)"; primary: String(bridge.settings.vosk_size) === "small"; onClicked: bridge.setSetting("vosk_size", "small"); ToolTip.visible: hovered; ToolTip.text: "vosk-model-small-ru-0.22 · для слабого CPU" }
                        PillButton { text: "Большая (~1,8 ГБ)"; primary: String(bridge.settings.vosk_size) !== "small"; onClicked: bridge.setSetting("vosk_size", "big"); ToolTip.visible: hovered; ToolTip.text: "vosk-model-ru-0.42 · точнее, тяжелее" }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: languageBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: languageBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Язык и перевод"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: "Один режим для Live, диктовки и транскрибации. EN→RU и RU→EN распознают речь и переводят текст локально (модель скачивается один раз)."
                        color: Theme.muted
                        font.pixelSize: Theme.fsLabel
                        wrapMode: Text.Wrap
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        PillButton {
                            text: "Русский"
                            primary: String(bridge.settings.speech_mode) === "ru"
                            onClicked: bridge.setSetting("speech_mode", "ru")
                        }
                        PillButton {
                            text: "English"
                            primary: String(bridge.settings.speech_mode) === "en"
                            onClicked: bridge.setSetting("speech_mode", "en")
                        }
                        PillButton {
                            text: "Другой язык"
                            primary: String(bridge.settings.speech_mode) === "multilingual"
                            onClicked: bridge.setSetting("speech_mode", "multilingual")
                            ToolTip.visible: hovered
                            ToolTip.text: "Whisper поддерживает много языков; выберите код ниже или оставьте автоопределение"
                        }
                        PillButton {
                            text: "EN → RU"
                            primary: String(bridge.settings.speech_mode) === "en_ru"
                            onClicked: bridge.setSetting("speech_mode", "en_ru")
                            ToolTip.visible: hovered
                            ToolTip.text: "Английская речь → русский текст, всё на этом компьютере"
                        }
                        PillButton {
                            text: "RU → EN"
                            primary: String(bridge.settings.speech_mode) === "ru_en"
                            onClicked: bridge.setSetting("speech_mode", "ru_en")
                            ToolTip.visible: hovered
                            ToolTip.text: "Русская речь → английский текст, всё на этом компьютере"
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: String(bridge.settings.speech_mode) === "multilingual"
                        Label { text: "Язык распознавания"; color: Theme.muted; font.pixelSize: Theme.fsSmall }
                        Dropdown {
                            id: languageChooser
                            Layout.fillWidth: true
                            model: [
                                { name: "Автоопределение", id: "auto" },
                                { name: "Русский", id: "ru" },
                                { name: "English", id: "en" },
                                { name: "中文", id: "zh" },
                                { name: "日本語", id: "ja" },
                                { name: "한국어", id: "ko" },
                                { name: "Deutsch", id: "de" },
                                { name: "Español", id: "es" },
                                { name: "Français", id: "fr" },
                                { name: "Italiano", id: "it" },
                                { name: "Português", id: "pt" },
                                { name: "Українська", id: "uk" },
                                { name: "العربية", id: "ar" },
                                { name: "हिन्दी", id: "hi" }
                            ]
                            textRole: "name"
                            currentIndex: {
                                var selected = String(bridge.settings.language || "auto")
                                for (var i = 0; i < model.length; i++)
                                    if (String(model[i].id) === selected) return i
                                return 0
                            }
                            onActivated: function(index) { bridge.setSetting("language", String(languageChooser.model[index].id)) }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: String(bridge.settings.speech_mode) === "en_ru"
                                 || String(bridge.settings.speech_mode) === "ru_en"
                        spacing: Theme.gapSm
                        Text {
                            Layout.fillWidth: true
                            text: String(bridge.translateModelState.message || "")
                            color: bridge.translateModelReady ? Theme.muted : Theme.faint
                            font.pixelSize: Theme.fsSmall
                            wrapMode: Text.Wrap
                        }
                        PillButton {
                            text: bridge.translateModelReady ? "Готово" : "Скачать модель"
                            enabled: !bridge.translateModelReady
                                     && String(bridge.translateModelState.phase || "") !== "download"
                                     && String(bridge.translateModelState.phase || "") !== "extract"
                                     && String(bridge.translateModelState.phase || "") !== "convert"
                            onClicked: bridge.prepareTranslateModel()
                        }
                        PillButton {
                            text: "Отмена"
                            visible: String(bridge.translateModelState.phase || "") === "download"
                                     || String(bridge.translateModelState.phase || "") === "extract"
                                     || String(bridge.translateModelState.phase || "") === "convert"
                         onClicked: bridge.cancelTranslateModel()
                         }
                     }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        Text {
                            Layout.fillWidth: true
                            text: "Свои модели: CTranslate2, язык источника → язык результата"
                            color: Theme.faint
                            font.pixelSize: Theme.fsSmall
                            wrapMode: Text.Wrap
                        }
                        PillButton {
                            text: "Импортировать модель"
                            compact: true
                            onClicked: bridge.importTranslationModel()
                        }
                    }
                    Repeater {
                        model: bridge.translationModels || []
                        delegate: RowLayout {
                            Layout.fillWidth: true
                            spacing: Theme.gapSm
                            Label {
                                Layout.fillWidth: true
                                text: "• " + String(modelData.label || modelData.id || "")
                                      + " · " + String(modelData.pair || "")
                                      + (modelData.ready ? " · готова" : " · нужна проверка")
                                color: modelData.ready ? Theme.muted : Theme.rec
                                font.pixelSize: Theme.fsSmall
                                elide: Text.ElideRight
                            }
                            PillButton {
                                compact: true
                                text: String(bridge.settings.translation_model_id || "") === String(modelData.id)
                                      ? "Выбрана" : "Выбрать"
                                enabled: Boolean(modelData.ready)
                                onClicked: bridge.setSetting("translation_model_id", String(modelData.id))
                            }
                        }
                    }
                        }
                    }
                    Rectangle {
                Layout.fillWidth: true
                implicitHeight: deviceBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: deviceBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: 10
                    Label { text: "Микрофон и устройства"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: "Диктовка всегда идёт с микрофона ниже. Live отдельно: микрофон, звук компьютера или Авто. Проверка микрофона записывает пару секунд и проигрывает сказанное в наушники - как в Discord."
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    Label { text: "Микрофон диктовки"; color: Theme.text; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: bridge.platformName === "win32"
                              ? "Если микрофона наушников нет в списке - Windows отдаёт только их вывод, без входа. Включите микрофон гарнитуры в Параметры → Система → Звук → Ввод, затем «Обновить»."
                              : bridge.platformName === "darwin"
                                ? "Разрешите микрофон в Системных настройках → Конфиденциальность. Для захвата системного звука нужен BlackHole или аналог."
                                : "Если микрофона нет в списке, проверьте PipeWire/PulseAudio и права приложения, затем «Обновить»."
                        color: Theme.faint
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Dropdown {
                            id: inputChooser
                            Layout.fillWidth: true
                            model: [{ name: "Системный микрофон", id: "" }].concat(bridge.devices)
                            textRole: "name"
                            currentIndex: {
                                var selected = String(bridge.settings.input_device)
                                for (var i = 0; i < model.length; i++) {
                                    if (String(model[i].id) === selected) return i
                                }
                                return 0
                            }
                            onActivated: function(index) {
                                var device = inputChooser.model[index]
                                bridge.setSetting("input_device", String(device.id))
                            }
                        }
                        PillButton { text: "Обновить"; onClicked: bridge.refreshDevices() }
                        PillButton {
                            text: bridge.deviceTest.phase === "listening" || bridge.deviceTest.phase === "starting" || bridge.deviceTest.phase === "playing"
                                  ? "Слушаю…"
                                  : "Проверить"
                            primary: true
                            enabled: !bridge.recording && !bridge.busy && bridge.deviceTest.phase !== "listening" && bridge.deviceTest.phase !== "starting" && bridge.deviceTest.phase !== "playing"
                            onClicked: bridge.testMicrophone()
                            ToolTip.visible: hovered
                            ToolTip.text: "Говорите 2–3 с, затем услышите себя в наушниках"
                        }
                    }
                    Label { text: "Источник Live"; color: Theme.text; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold }
                    Label {
                        visible: !bridge.systemAudioSupported
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        color: Theme.muted
                        font.pixelSize: Theme.fsCaption
                        text: bridge.platformName === "darwin"
                              ? "Системный звук на macOS появится после установки виртуального входа (BlackHole и т.п.). Пока используйте микрофон."
                              : "Системный звук на Linux - через monitor PulseAudio/PipeWire. Если их нет в списке, используйте микрофон."
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        PillButton { text: "Микрофон"; primary: String(bridge.settings.live_source) === "microphone"; onClicked: bridge.setSetting("live_source", "microphone") }
                        PillButton {
                            text: "Звук системы"
                            primary: String(bridge.settings.live_source) === "system"
                            enabled: bridge.systemAudioSupported || bridge.platformName === "win32"
                            onClicked: bridge.setSetting("live_source", "system")
                        }
                        PillButton {
                            text: "Авто"
                            primary: String(bridge.settings.live_source) === "mixed"
                            enabled: bridge.systemAudioSupported || bridge.platformName === "win32"
                            onClicked: bridge.setSetting("live_source", "mixed")
                            ToolTip.visible: hovered
                            ToolTip.text: "Микрофон и звук компьютера одновременно"
                        }
                        Item { Layout.fillWidth: true }
                        PillButton { text: "Проверить Live"; onClicked: bridge.testLiveSource(); enabled: !bridge.recording && !bridge.busy }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: String(bridge.settings.live_source) === "system" || String(bridge.settings.live_source) === "mixed"
                        Dropdown {
                            id: loopbackChooser
                            Layout.fillWidth: true
                            model: [{ name: bridge.platformName === "win32" ? "Системный вывод по умолчанию" : "Monitor / виртуальный вход", id: "" }].concat(bridge.loopbacks)
                            textRole: "name"
                            currentIndex: {
                                var selected = String(bridge.settings.loopback_device)
                                for (var i = 0; i < model.length; i++) {
                                    if (String(model[i].id) === selected) return i
                                }
                                return 0
                            }
                            onActivated: function(index) {
                                var device = loopbackChooser.model[index]
                                bridge.setSetting("loopback_device", String(device.id))
                            }
                        }
                        PillButton { text: "Обновить"; onClicked: bridge.refreshLoopbacks() }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Dropdown {
                            id: outputChooser
                            Layout.fillWidth: true
                            model: [{ name: "Системный вывод", id: "" }].concat(bridge.outputs)
                            textRole: "name"
                            currentIndex: {
                                var selected = String(bridge.settings.output_device)
                                for (var i = 0; i < model.length; i++) {
                                    if (String(model[i].id) === selected) return i
                                }
                                return 0
                            }
                            onActivated: function(index) {
                                var device = outputChooser.model[index]
                                bridge.setSetting("output_device", String(device.id))
                            }
                        }
                        PillButton { text: "Обновить"; onClicked: bridge.refreshOutputs() }
                        PillButton { text: "Тон"; onClicked: bridge.testOutputDevice() }
                        PillButton { text: "Loopback"; primary: String(bridge.settings.live_source) === "system" || String(bridge.settings.live_source) === "mixed"; onClicked: bridge.testSystemLoopback() }
                    }
                    // Уровень проверки устройства. Шкала та же,
                    // что у осциллограммы, поэтому «тихо» здесь
                    // и «тихо» на острове выглядят одинаково.
                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 6
                        Rectangle {
                            anchors.fill: parent
                            radius: 3
                            color: Theme.hairline
                        }
                        Rectangle {
                            height: parent.height
                            radius: 3
                            width: parent.width * Theme.levelShape(bridge.deviceTest.level)
                            color: Theme.text
                            Behavior on width { NumberAnimation { duration: 110; easing.type: Easing.OutQuad } }
                        }
                    }
                    Label {
                        text: {
                            var phase = String(bridge.deviceTest.phase || "")
                            if (phase === "listening" || phase === "starting")
                                return bridge.deviceTest.message || "Говорите сейчас - полоска должна двигаться."
                            if (phase === "playing")
                                return bridge.deviceTest.message || "Слушаем запись…"
                            return bridge.deviceTest.message || "Проверка не сохраняет запись на диск."
                        }
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: audioBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: audioBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Обработка аудио"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: "Для постоянного фонового шума можно включить мягкое спектральное подавление. Исходная запись не меняется."
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            Layout.fillWidth: true
                            text: "Подсказка Whisper"
                            color: Theme.text
                            font.pixelSize: Theme.fsLabel
                        }
                        TextField {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 360
                            maximumLength: 700
                            text: String(bridge.settings.model_prompt || "")
                            placeholderText: "Например: названия компаний и технические термины"
                            onEditingFinished: bridge.setSetting("model_prompt", text)
                        }
                    }
                    Label {
                        Layout.fillWidth: true
                        text: "Это контекст для распознавания: термины и стиль пунктуации. Он не переписывает сохранённый текст и не отправляется на сервер."
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { Layout.fillWidth: true; text: "Подавление стационарного шума"; color: Theme.text; font.pixelSize: Theme.fsLabel }
                        ToggleSwitch {
                            checked: Boolean(bridge.settings.noise_reduction)
                            onToggled: bridge.setSetting("noise_reduction", checked)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: Boolean(bridge.settings.noise_reduction)
                        Label { Layout.fillWidth: true; text: "Сила фильтра: " + Math.round(Number(bridge.settings.noise_reduction_strength || 0.75) * 100) + "%"; color: Theme.muted; font.pixelSize: Theme.fsSmall }
                        PillButton { text: "Мягче"; compact: true; onClicked: bridge.setSetting("noise_reduction_strength", 0.45) }
                        PillButton { text: "Сильнее"; compact: true; onClicked: bridge.setSetting("noise_reduction_strength", 0.85) }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: Boolean(bridge.settings.noise_reduction)
                        Label { Layout.fillWidth: true; text: "Фильтр низких частот: " + (Number(bridge.settings.noise_highpass_hz || 0) > 0 ? Number(bridge.settings.noise_highpass_hz).toFixed(0) + " Гц" : "выкл."); color: Theme.muted; font.pixelSize: Theme.fsSmall }
                        PillButton { text: "Выкл."; compact: true; onClicked: bridge.setSetting("noise_highpass_hz", 0) }
                        PillButton { text: "80 Гц"; compact: true; onClicked: bridge.setSetting("noise_highpass_hz", 80) }
                        PillButton { text: "120 Гц"; compact: true; onClicked: bridge.setSetting("noise_highpass_hz", 120) }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { Layout.fillWidth: true; text: "Live-окно: " + Number(bridge.settings.live_preview_window_seconds || 1.8).toFixed(1) + " с"; color: Theme.muted; font.pixelSize: Theme.fsSmall }
                        PillButton { text: "Короче"; compact: true; onClicked: bridge.setSetting("live_preview_window_seconds", Math.max(0.4, Number(bridge.settings.live_preview_window_seconds || 1.8) - 0.2)) }
                        PillButton { text: "Длиннее"; compact: true; onClicked: bridge.setSetting("live_preview_window_seconds", Math.min(8.0, Number(bridge.settings.live_preview_window_seconds || 1.8) + 0.2)) }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: islandBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: islandBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Диктовка и остров"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: bridge.hotkeysAvailable
                              ? "Глобальные клавиши работают, даже когда окно свёрнуто. Диктовка по умолчанию: Ctrl+Alt+Space."
                              : (bridge.platformName === "darwin"
                                 ? "Глобальные клавиши неактивны. Разрешите доступ в Системных настройках → Конфиденциальность → Универсальный доступ, затем перезапустите DotAudio."
                                 : "Глобальные клавиши недоступны (нет pynput/дисплея или Wayland без прав). Запускайте запись кнопкой или через окно приложения.")
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    ToggleSwitch {
                        text: "Удерживать клавишу, чтобы диктовать"
                        checked: Boolean(bridge.settings.dictate_hold)
                        onToggled: bridge.setSetting("dictate_hold", checked)
                    }
                    ToggleSwitch {
                        text: "Вставлять текст в активное окно"
                        checked: Boolean(bridge.settings.auto_paste)
                        onToggled: bridge.setSetting("auto_paste", checked)
                    }
                    Label {
                        text: Boolean(bridge.settings.auto_paste)
                            ? "После диктовки текст уточняется, копируется и вставляется в то окно, где вы работали. Enter не нажимается."
                            : "Текст только копируется в буфер; вставить можно самому или клавишей вставки."
                        color: Theme.faint
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: "Непрозрачность"; color: Theme.muted; font.pixelSize: Theme.fsLabel; Layout.preferredWidth: 118 }
                        Slider {
                            id: opacitySlider
                            Layout.fillWidth: true
                            from: 0.86
                            to: 1
                            value: Number(bridge.settings.island_opacity)
                            onMoved: bridge.setSetting("island_opacity", value)
                            background: Rectangle {
                                x: opacitySlider.leftPadding
                                y: (opacitySlider.height - height) / 2
                                width: opacitySlider.availableWidth
                                height: 4
                                radius: 2
                                color: Theme.fill
                                Rectangle {
                                    width: opacitySlider.position * parent.width
                                    height: parent.height
                                    radius: 2
                                    color: Theme.text
                                }
                            }
                            handle: Rectangle {
                                x: opacitySlider.leftPadding + opacitySlider.visualPosition * (opacitySlider.availableWidth - width)
                                y: (opacitySlider.height - height) / 2
                                width: 18
                                height: 18
                                radius: 9
                                color: opacitySlider.pressed ? "#d6d6d2" : Theme.text
                                border.width: 1
                                border.color: Theme.borderHi
                                scale: opacitySlider.pressed ? 1.1 : 1
                                Behavior on scale {
                                    NumberAnimation {
                                        duration: Theme.fastMs
                                        easing.type: Easing.Bezier
                                        easing.bezierCurve: Theme.easeSpring
                                    }
                                }
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        ToggleSwitch { text: "Пропускать клики"; checked: Boolean(bridge.settings.island_click_through); onToggled: bridge.setIslandClickThrough(checked) }
                        Item { Layout.fillWidth: true }
                        ToggleSwitch { text: "Запоминать позицию"; checked: Boolean(bridge.settings.island_snap); onToggled: bridge.setSetting("island_snap", checked) }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: hotkeysBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: hotkeysBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapMd
                    Label { text: "Горячие клавиши"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text {
                        Layout.fillWidth: true
                        text: "Для каждого действия выберите пресет или введите свою комбинацию (например Ctrl+Alt+D). Комбинации не должны совпадать."
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                    }
                    Repeater {
                        model: bridge.hotkeyActions
                        delegate: ColumnLayout {
                            id: actionRow
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            spacing: 6
                            Label {
                                text: String(actionRow.modelData.title || "")
                                color: Theme.text
                                font.pixelSize: Theme.fsBody
                                font.weight: Font.DemiBold
                            }
                            Label {
                                Layout.fillWidth: true
                                text: String(actionRow.modelData.hint || "")
                                color: Theme.faint
                                font.pixelSize: Theme.fsSmall
                                wrapMode: Text.Wrap
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: actionRow.modelData.presets || []
                                    PillButton {
                                        required property string modelData
                                        text: modelData
                                        primary: String(actionRow.modelData.current) === modelData
                                        onClicked: bridge.setActionHotkey(String(actionRow.modelData.id), modelData)
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                TextField {
                                    id: customCombo
                                    Layout.fillWidth: true
                                    text: String(actionRow.modelData.current || "")
                                    placeholderText: "Своя комбинация"
                                    color: Theme.text
                                    placeholderTextColor: Theme.muted
                                    selectByMouse: true
                                    onEditingFinished: bridge.setActionHotkey(String(actionRow.modelData.id), text.trim())
                                    background: Rectangle {
                                        radius: 12
                                        color: Theme.fill
                                        border.width: 1
                                        border.color: Theme.border
                                    }
                                }
                                PillButton {
                                    text: "Применить"
                                    primary: true
                                    onClicked: bridge.setActionHotkey(String(actionRow.modelData.id), customCombo.text.trim())
                                }
                            }
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                Layout.topMargin: 4
                                color: Theme.hairline
                                visible: actionRow.index < bridge.hotkeyActions.length - 1
                            }
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: overlayBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: overlayBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Субтитры на экране"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text { Layout.fillWidth: true; text: "Отдельное окно для зала: крупный текст, без кнопок, клики проходят сквозь."; color: Theme.muted; font.pixelSize: Theme.fsLabel; wrapMode: Text.Wrap }
                    RowLayout {
                        Layout.fillWidth: true
                        ToggleSwitch { text: "Показать на экране"; checked: Boolean(bridge.settings.caption_overlay); onToggled: bridge.setSetting("caption_overlay", checked) }
                        Item { Layout.fillWidth: true }
                        PillButton { text: "Меньше"; primary: bridge.settings.caption_size === "sm"; onClicked: bridge.setSetting("caption_size", "sm") }
                        PillButton { text: "Средние"; primary: bridge.settings.caption_size === "md"; onClicked: bridge.setSetting("caption_size", "md") }
                        PillButton { text: "Крупные"; primary: bridge.settings.caption_size === "lg"; onClicked: bridge.setSetting("caption_size", "lg") }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        PillButton { text: "Обычный контраст"; primary: String(bridge.settings.caption_contrast) !== "high"; onClicked: bridge.setSetting("caption_contrast", "normal") }
                        PillButton { text: "Высокий контраст"; primary: String(bridge.settings.caption_contrast) === "high"; onClicked: bridge.setSetting("caption_contrast", "high") }
                        Item { Layout.fillWidth: true }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        PillButton { text: "Сверху"; primary: String(bridge.settings.caption_position) === "top"; onClicked: bridge.setSetting("caption_position", "top") }
                        PillButton { text: "Снизу"; primary: String(bridge.settings.caption_position) !== "top" && String(bridge.settings.caption_position) !== "floating"; onClicked: bridge.setSetting("caption_position", "bottom") }
                        PillButton { text: "Плавающие"; primary: String(bridge.settings.caption_position) === "floating"; onClicked: bridge.setSetting("caption_position", "floating") }
                        Item { Layout.fillWidth: true }
                        PillButton {
                            compact: true
                            visible: String(bridge.settings.caption_position) === "floating"
                            text: "Вернуть вниз"
                            onClicked: bridge.resetCaptionPosition()
                            ToolTip.visible: hovered
                            ToolTip.text: "Сбросить сохранённое положение плавающих субтитров"
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        ToggleSwitch { text: "Скрывать в паузе"; checked: Boolean(bridge.settings.caption_autohide); onToggled: bridge.setSetting("caption_autohide", checked) }
                        Item { Layout.fillWidth: true }
                        ToggleSwitch { text: "Закрепить (клики сквозь)"; checked: Boolean(bridge.settings.caption_locked); onToggled: bridge.setSetting("caption_locked", checked) }
                    }
                    ToggleSwitch {
                        text: "Без анимации слов"
                        checked: Boolean(bridge.settings.reduce_motion)
                        onToggled: bridge.setSetting("reduce_motion", checked)
                    }
                    Label {
                        text: Boolean(bridge.settings.caption_locked)
                              ? "Субтитры не перехватывают мышь. Снимите закрепление, чтобы перетащить окно зала."
                              : "Перетащите окно субтитров. Положение сохранится как плавающее."
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Repeater {
                            model: Qt.application.screens
                            PillButton {
                                required property int index
                                text: index === 0 ? "Экран 1" : "Экран " + (index + 1)
                                primary: Number(bridge.settings.caption_screen) === index || (Number(bridge.settings.caption_screen) < 0 && index === 0)
                                onClicked: bridge.setSetting("caption_screen", index)
                            }
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: liveBox.implicitHeight + 2 * Theme.padCard
                radius: Theme.radiusLg
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: liveBox
                    anchors.fill: parent
                    anchors.margins: Theme.padCard
                    spacing: Theme.gapSm
                    Label { text: "Live-окно и текст"; color: Theme.text; font.pixelSize: Theme.fsTitle; font.weight: Font.DemiBold }
                    Text { Layout.fillWidth: true; text: "При Live остров превращается в одно окно. Размер - пресетами или руками за угол, замок фиксирует положение и размер."; color: Theme.muted; wrapMode: Text.Wrap; font.pixelSize: Theme.fsSmall }
                    RowLayout {
                        Layout.fillWidth: true
                        ToggleSwitch { text: "Авто-окно при старте Live"; checked: Boolean(bridge.settings.live_auto_window); onToggled: bridge.setSetting("live_auto_window", checked) }
                        Item { Layout.fillWidth: true }
                        ToggleSwitch { text: "Замок"; checked: Boolean(bridge.settings.live_locked); onToggled: bridge.setSetting("live_locked", checked) }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: "Размер пресет"; color: Theme.muted; font.pixelSize: Theme.fsLabel }
                        PillButton { text: "Малый"; primary: String(bridge.settings.live_size) === "small"; onClicked: bridge.setSetting("live_size", "small") }
                        PillButton { text: "Средний"; primary: String(bridge.settings.live_size) === "standard"; onClicked: bridge.setSetting("live_size", "standard") }
                        PillButton { text: "Широкий"; primary: String(bridge.settings.live_size) === "wide"; onClicked: bridge.setSetting("live_size", "wide") }
                        PillButton { text: "Высокий"; primary: String(bridge.settings.live_size) === "tall"; onClicked: bridge.setSetting("live_size", "tall") }
                        Item { Layout.fillWidth: true }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        ToggleSwitch { text: "Таймкод у каждой фразы"; checked: Boolean(bridge.settings.live_show_times); onToggled: bridge.setSetting("live_show_times", checked) }
                        Item { Layout.fillWidth: true }
                    }
                    Label {
                        text: "Черновик Live"
                        color: Theme.text
                        font.pixelSize: Theme.fsLabel
                        Layout.topMargin: Theme.gapSm
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.gapSm
                        PillButton {
                            text: "Авто"
                            primary: String(bridge.settings.live_draft_model) === "auto"
                            onClicked: bridge.setSetting("live_draft_model", "auto")
                        }
                        PillButton {
                            text: "base"
                            primary: String(bridge.settings.live_draft_model) === "base"
                            onClicked: bridge.setSetting("live_draft_model", "base")
                        }
                        PillButton {
                            text: "small"
                            primary: String(bridge.settings.live_draft_model) === "small"
                            onClicked: bridge.setSetting("live_draft_model", "small")
                        }
                        PillButton {
                            text: "Одна модель"
                            primary: String(bridge.settings.live_draft_model) === "off"
                            onClicked: bridge.setSetting("live_draft_model", "off")
                        }
                        Item { Layout.fillWidth: true }
                    }
                    Label {
                        text: "Черновик считает лёгкая модель, финал - выбранная: текст успевает за речью, а в историю идёт точный. «Авто» включает каскад, когда финал тяжелее small."
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    Label {
                        text: "Live всегда финалит greedy (луч 1): от звука к тексту быстрее, без потери русского на коротком окне. Профиль «Сбалансированный»/beam остаётся для файлов и диктовки."
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    Label {
                        text: "Комбинация выхода настраивается в блоке «Горячие клавиши» выше."
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                }
            }
        }
    }
}
