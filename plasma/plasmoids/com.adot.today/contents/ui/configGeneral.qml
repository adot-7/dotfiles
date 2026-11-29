import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import QtQuick.Dialogs as Dialogs
import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

// Settings for Today. Every field is optional: empty ones fall back to ~/.config/today-hub/config.json
// if you have one, and the widget shows a hint where something still needs setting up.
KCM.SimpleKCM {
    property alias cfg_vaultDir: vaultDir.text
    property alias cfg_vaultName: vaultName.text
    property alias cfg_tasksFile: tasksFile.text
    property alias cfg_inboxFile: inboxFile.text
    property alias cfg_calendar: calendar.text
    property alias cfg_sheetUrl: sheetUrl.text
    property alias cfg_sheetToken: sheetToken.text
    property string cfg_vaultDirDefault
    property string cfg_vaultNameDefault
    property string cfg_tasksFileDefault
    property string cfg_inboxFileDefault
    property string cfg_calendarDefault
    property string cfg_sheetUrlDefault
    property string cfg_sheetTokenDefault

    function localPath(url) { return decodeURIComponent(url.toString().replace(/^file:\/\//, "")) }

    Dialogs.FolderDialog {
        id: folderDialog
        title: "Obsidian vault folder"
        onAccepted: vaultDir.text = localPath(selectedFolder)
    }
    Dialogs.FileDialog {
        id: icsDialog
        title: "Calendar file (.ics)"
        nameFilters: ["Calendar files (*.ics)", "All files (*)"]
        onAccepted: calendar.text = localPath(selectedFile)
    }

    Kirigami.FormLayout {
        Kirigami.Separator { Kirigami.FormData.isSection: true; Kirigami.FormData.label: "Obsidian (tasks and inbox)" }
        RowLayout {
            Kirigami.FormData.label: "Vault folder:"
            QQC2.TextField { id: vaultDir; Layout.fillWidth: true; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "~/Documents/MyVault" }
            QQC2.Button { icon.name: "document-open-folder"; onClicked: folderDialog.open(); QQC2.ToolTip.text: "Choose folder"; QQC2.ToolTip.visible: hovered }
        }
        QQC2.TextField { id: vaultName; Kirigami.FormData.label: "Vault name:"; placeholderText: "the folder's name"
                         QQC2.ToolTip.text: "Only needed if Obsidian knows the vault by another name (used for the Open in Obsidian buttons)"; QQC2.ToolTip.visible: hovered }
        QQC2.TextField { id: tasksFile; Kirigami.FormData.label: "Tasks file:"; placeholderText: "Tasks.md" }
        QQC2.TextField { id: inboxFile; Kirigami.FormData.label: "Inbox file:"; placeholderText: "Inbox.md" }
        QQC2.Label {
            Layout.fillWidth: true; Layout.maximumWidth: Kirigami.Units.gridUnit * 24
            wrapMode: Text.WordWrap; opacity: 0.7; font: Kirigami.Theme.smallFont
            text: "Paths are inside the vault (for example private/Tasks.md) and are created when needed. Tasks keep Today and Later sections; done tasks move to “Tasks Archive.md” the next day."
        }

        Kirigami.Separator { Kirigami.FormData.isSection: true; Kirigami.FormData.label: "Calendar" }
        RowLayout {
            Kirigami.FormData.label: "iCal URL or file:"
            QQC2.TextField { id: calendar; Layout.fillWidth: true; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "https://calendar.google.com/calendar/ical/…/basic.ics"; echoMode: activeFocus || text.indexOf("://") < 0 ? TextInput.Normal : TextInput.Password }
            QQC2.Button { icon.name: "document-open"; onClicked: icsDialog.open(); QQC2.ToolTip.text: "Choose a .ics file"; QQC2.ToolTip.visible: hovered }
        }
        QQC2.Label {
            Layout.fillWidth: true; Layout.maximumWidth: Kirigami.Units.gridUnit * 24
            wrapMode: Text.WordWrap; opacity: 0.7; font: Kirigami.Theme.smallFont
            text: "Google Calendar: Settings → your calendar → Integrate calendar → “Secret address in iCal format”. Read-only; kept in ~/.config/today-hub/widgets.json (private). Needs Python packages: pip install --user icalendar recurring-ical-events"
        }

        Kirigami.Separator { Kirigami.FormData.isSection: true; Kirigami.FormData.label: "Google Sheet log (optional)" }
        QQC2.TextField { id: sheetUrl; Kirigami.FormData.label: "Web app URL:"; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "https://script.google.com/macros/s/…/exec" }
        QQC2.TextField { id: sheetToken; Kirigami.FormData.label: "Token:"; echoMode: TextInput.Password }
        QQC2.Label {
            Layout.fillWidth: true; Layout.maximumWidth: Kirigami.Units.gridUnit * 24
            wrapMode: Text.WordWrap; opacity: 0.7; font: Kirigami.Theme.smallFont
            text: "Sticky notes (Meta+N, set under Keyboard Shortcuts) can also add a row to a Google Sheet. Paste sheet-log.gs from the project page into Extensions → Apps Script, deploy it as a web app, and enter its URL and token here."
        }
    }
}
