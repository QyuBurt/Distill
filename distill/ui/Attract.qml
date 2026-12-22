import QtQuick

Item {
    id: root
    signal frame()
    property real trailerX: 0
    property real trailerY: 0
    property real trailerW: width
    property real trailerH: height
    property bool playing: false
    FrameAnimation {
        running: root.playing
        onTriggered: root.frame()
    }

    Component {
        id: plane
        Image {
            cache: false
            asynchronous: false
            smooth: true
        }
    }
    function newLayer() {
        return plane.createObject(root)
    }

    // A missing multimedia plugin must not prevent a stills-only show.
    Loader {
        id: trailer
        z: 103.6
        x: root.trailerX
        y: root.trailerY
        width: root.trailerW
        height: root.trailerH
        clip: true
        active: false
        source: "Trailer.qml"
        opacity: 0
    }
    function loadVideo() {
        trailer.active = true
        return trailer.item
    }
    property alias videoOpacity: trailer.opacity
}
