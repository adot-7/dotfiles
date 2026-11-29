import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import QtQuick.Dialogs as Dialogs
import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

// Settings for Focus. Both fields are optional: empty ones use the Today widget's settings
// (or ~/.config/today-hub/config.json). Without any tasks file the timer still works, just without a task list.
KCM.SimpleKCM {
    property alias cfg_vaultDir: vaultDir.text
    property alias cfg_tasksFile: tasksFile.text
    property string cfg_vaultDirDefault
    property string cfg_tasksFileDefault

    Dialogs.FolderDialog {
        id: folderDialog
        title: "Obsidian vault folder"
        onAccepted: vaultDir.text = decodeURIComponent(selectedFolder.toString().replace(/^file:\/\//, ""))
    }

    Kirigami.FormLayout {
        RowLayout {
            Kirigami.FormData.label: "Vault folder:"
            QQC2.TextField { id: vaultDir; Layout.fillWidth: true; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "same as the Today widget" }
            QQC2.Button { icon.name: "document-open-folder"; onClicked: folderDialog.open(); QQC2.ToolTip.text: "Choose folder"; QQC2.ToolTip.visible: hovered }
        }
        QQC2.TextField { id: tasksFile; Kirigami.FormData.label: "Tasks file:"; placeholderText: "Tasks.md" }
        QQC2.Label {
            Layout.fillWidth: true; Layout.maximumWidth: Kirigami.Units.gridUnit * 24
            wrapMode: Text.WordWrap; opacity: 0.7; font: Kirigami.Theme.smallFont
            text: "Pick a task for each session from this file's open tasks. Finished sessions are logged to Focus.md next to it. Leave both empty to use the Today widget's settings."
        }
    }
}
