import QtMultimedia

VideoOutput {
    property bool preview: false
    fillMode: preview ? VideoOutput.PreserveAspectFit : VideoOutput.PreserveAspectCrop
}
