import QtQuick

Item {
    id: root
    signal frame()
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
        z: 101
        anchors.fill: parent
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
