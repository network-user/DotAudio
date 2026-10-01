import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "Theme.js" as Theme

// Прямой эфир по HTTP(S): до четырёх строк «название | адрес».
Item {
    id: root

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.padCard
        spacing: Theme.gapMd

        Label {
            text: "Эфир"
            color: Theme.text
            font.pixelSize: Theme.fsTitle
            font.weight: Font.DemiBold
        }
        Text {
            Layout.fillWidth: true
            text: "До четырёх прямых ссылок HTTP(S). Каждая строка: название | адрес. Страницы сайтов не открываются."
            color: Theme.muted
            font.pixelSize: Theme.fsLabel
            wrapMode: Text.Wrap
        }
        TextArea {
            id: channelsBox
            Layout.fillWidth: true
            Layout.preferredHeight: 96
            placeholderText: "Новости | https://example.com/stream"
            color: Theme.text
            placeholderTextColor: Theme.faint
            wrapMode: TextArea.Wrap
            selectByMouse: true
            background: Rectangle {
                radius: Theme.radiusMd
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
            }
            Component.onCompleted: text = String(bridge.settings.channels || "")
            onEditingFinished: bridge.setSetting("channels", text)
        }
        TextField {
            id: keywordsBox
            Layout.fillWidth: true
            placeholderText: "Ключевые слова через запятую"
            color: Theme.text
            placeholderTextColor: Theme.faint
            leftPadding: 16
            rightPadding: 16
            selectByMouse: true
            background: Rectangle {
                radius: Theme.radiusMd
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
            }
            Component.onCompleted: text = String(bridge.settings.keywords || "")
            onEditingFinished: bridge.setSetting("keywords", text)
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.gapSm
            PillButton {
                text: bridge.recording && bridge.page === "monitor" ? "Остановить" : "Слушать эфир"
                primary: true
                onClicked: bridge.toggleRecording()
            }
            Label {
                Layout.fillWidth: true
                text: bridge.monitorNote.length ? bridge.monitorNote : (bridge.recording && bridge.page === "monitor" ? bridge.status : "")
                color: Theme.muted
                font.pixelSize: Theme.fsSmall
                wrapMode: Text.Wrap
                elide: Text.ElideRight
            }
        }
        Label {
            visible: bridge.hits.length === 0
            text: "Совпадения появятся здесь. Если клипа нет, фраза всё равно останется в списке."
            color: Theme.faint
            font.pixelSize: Theme.fsSmall
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
        ListView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: Theme.gapSm
            model: bridge.hits
            delegate: Rectangle {
                required property var modelData
                width: ListView.view.width
                implicitHeight: hitColumn.implicitHeight + 20
                radius: Theme.radiusMd
                color: Theme.surface
                border.width: 1
                border.color: Theme.border
                ColumnLayout {
                    id: hitColumn
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    spacing: 4
                    Label {
                        Layout.fillWidth: true
                        text: String(modelData.source || "Эфир") + " · " + String(modelData.matches || modelData.keyword || "")
                        color: Theme.text
                        font.pixelSize: Theme.fsSmall
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Label {
                        Layout.fillWidth: true
                        text: String(modelData.text || "")
                        color: Theme.muted
                        font.pixelSize: Theme.fsSmall
                        wrapMode: Text.Wrap
                        maximumLineCount: 3
                        elide: Text.ElideRight
                    }
                    Label {
                        Layout.fillWidth: true
                        text: (modelData.clip_path || modelData.clip_missing === false) && String(modelData.clip_path || "").length
                              ? "Клип сохранён"
                              : "Клип не сохранился"
                        color: Theme.faint
                        font.pixelSize: Theme.fsMicro
                    }
                }
            }
        }
    }
}
