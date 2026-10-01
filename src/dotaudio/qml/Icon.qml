import QtQuick
import "Theme.js" as Theme

Item {
    id: root
    property string name: "live"
    property color ink: Theme.ink
    property real stroke: 1.6
    width: 20
    height: 20

    onNameChanged: canvas.requestPaint()
    onInkChanged: canvas.requestPaint()
    onWidthChanged: canvas.requestPaint()
    onHeightChanged: canvas.requestPaint()
    onStrokeChanged: canvas.requestPaint()

    RotationAnimator on rotation {
        running: root.name === "spinner"
        loops: Animation.Infinite
        duration: 900
        from: 0
        to: 360
    }

    Canvas {
        id: canvas
        anchors.fill: parent
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            ctx.scale(width / 20, height / 20)
            ctx.strokeStyle = root.ink
            ctx.fillStyle = root.ink
            ctx.lineWidth = root.stroke
            ctx.lineCap = "round"
            ctx.lineJoin = "round"
            switch (root.name) {
            case "live":
                rounded(ctx, 3.5, 5.5, 13, 9, 2.5)
                ctx.stroke()
                line(ctx, 6.5, 8.5, 13.5, 8.5)
                line(ctx, 6.5, 11.5, 11.5, 11.5)
                break
            case "monitor":
                ctx.beginPath()
                ctx.arc(10, 10, 2.2, 0, Math.PI * 2)
                ctx.fill()
                ctx.beginPath()
                ctx.arc(10, 10, 5.2, -0.8, 0.8)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(10, 10, 5.2, Math.PI - 0.8, Math.PI + 0.8)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(10, 10, 8.2, -0.6, 0.6)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(10, 10, 8.2, Math.PI - 0.6, Math.PI + 0.6)
                ctx.stroke()
                break
            case "dictation":
                rounded(ctx, 7.5, 3.5, 5, 8, 2.5)
                ctx.stroke()
                ctx.beginPath()
                ctx.moveTo(5.5, 10)
                ctx.quadraticCurveTo(5.5, 14.5, 10, 14.5)
                ctx.quadraticCurveTo(14.5, 14.5, 14.5, 10)
                ctx.stroke()
                line(ctx, 10, 14.5, 10, 16.5)
                line(ctx, 7.5, 16.5, 12.5, 16.5)
                break
            case "rec":
                ctx.beginPath()
                ctx.arc(10, 10, 5, 0, Math.PI * 2)
                ctx.fill()
                break
            case "stop":
                rounded(ctx, 6, 6, 8, 8, 1.5)
                ctx.fill()
                break
            case "expand":
                line(ctx, 5, 8, 10, 13)
                line(ctx, 10, 13, 15, 8)
                break
            case "collapse":
                line(ctx, 5, 12, 10, 7)
                line(ctx, 10, 7, 15, 12)
                break
            case "maximize":
                rounded(ctx, 5.5, 5.5, 9, 9, 1.6)
                ctx.stroke()
                break
            case "restore":
                rounded(ctx, 4.2, 7.2, 8.6, 8.6, 1.4)
                ctx.stroke()
                rounded(ctx, 7.2, 4.2, 8.6, 8.6, 1.4)
                ctx.stroke()
                break
            case "copy":
                rounded(ctx, 6.5, 6.5, 8.5, 10, 1.6)
                ctx.stroke()
                rounded(ctx, 4.2, 3.8, 8.5, 10, 1.6)
                ctx.stroke()
                break
            case "close":
                line(ctx, 6, 6, 14, 14)
                line(ctx, 14, 6, 6, 14)
                break
            case "warning":
                ctx.beginPath()
                ctx.moveTo(10, 3.5)
                ctx.lineTo(17.2, 16.2)
                ctx.lineTo(2.8, 16.2)
                ctx.closePath()
                ctx.stroke()
                line(ctx, 10, 8, 10, 12.2)
                ctx.beginPath()
                ctx.arc(10, 14.4, 0.7, 0, Math.PI * 2)
                ctx.fill()
                break
            case "spinner":
                ctx.beginPath()
                ctx.arc(10, 10, 6, 0.2, Math.PI * 1.55)
                ctx.stroke()
                break
            case "overlay":
                rounded(ctx, 3.5, 4.5, 13, 11, 2)
                ctx.stroke()
                line(ctx, 5.5, 13.5, 14.5, 13.5)
                break
            case "check":
                ctx.beginPath()
                ctx.moveTo(4.5, 10.5)
                ctx.lineTo(8.2, 14.2)
                ctx.lineTo(15.5, 6.2)
                ctx.stroke()
                break
            case "media":
                ctx.beginPath()
                ctx.moveTo(7, 5)
                ctx.lineTo(15, 10)
                ctx.lineTo(7, 15)
                ctx.closePath()
                ctx.fill()
                break
            case "pause":
                rounded(ctx, 5.5, 4.5, 3.2, 11, 1)
                ctx.fill()
                rounded(ctx, 11.3, 4.5, 3.2, 11, 1)
                ctx.fill()
                break
            case "volume":
                // Динамик + две дуги громкости.
                ctx.beginPath()
                ctx.moveTo(3.5, 7.5)
                ctx.lineTo(7, 7.5)
                ctx.lineTo(10.5, 4.5)
                ctx.lineTo(10.5, 15.5)
                ctx.lineTo(7, 12.5)
                ctx.lineTo(3.5, 12.5)
                ctx.closePath()
                ctx.fill()
                ctx.beginPath()
                ctx.arc(11.2, 10, 3.2, -0.7, 0.7)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(11.2, 10, 5.4, -0.7, 0.7)
                ctx.stroke()
                break
            case "mute":
                ctx.beginPath()
                ctx.moveTo(3.5, 7.5)
                ctx.lineTo(7, 7.5)
                ctx.lineTo(10.5, 4.5)
                ctx.lineTo(10.5, 15.5)
                ctx.lineTo(7, 12.5)
                ctx.lineTo(3.5, 12.5)
                ctx.closePath()
                ctx.fill()
                line(ctx, 13, 7, 17, 13)
                line(ctx, 17, 7, 13, 13)
                break
            case "models":
                ctx.beginPath()
                ctx.arc(10, 6.5, 2.1, 0, Math.PI * 2)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(6, 13.5, 2.1, 0, Math.PI * 2)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(14, 13.5, 2.1, 0, Math.PI * 2)
                ctx.stroke()
                line(ctx, 9, 8.2, 7.2, 11.6)
                line(ctx, 11, 8.2, 12.8, 11.6)
                break
            case "assistant":
                // Реплика с искрой: чат, который отвечает сам, а не просто
                // показывает текст, как значок "live".
                rounded(ctx, 2.8, 3.8, 14.4, 10.4, 3)
                ctx.stroke()
                ctx.beginPath()
                ctx.moveTo(6.8, 14.2)
                ctx.lineTo(5.9, 17.4)
                ctx.lineTo(9.8, 14.2)
                ctx.stroke()
                line(ctx, 10, 6.4, 10, 11.6)
                line(ctx, 7.4, 9, 12.6, 9)
                break
            case "history":
                ctx.beginPath()
                ctx.arc(10, 10.5, 6.2, 0, Math.PI * 2)
                ctx.stroke()
                line(ctx, 10, 10.5, 10, 6.8)
                line(ctx, 10, 10.5, 13.2, 12.4)
                break
            case "settings":
                line(ctx, 4, 7, 16, 7)
                line(ctx, 4, 13, 16, 13)
                ctx.beginPath()
                ctx.arc(8, 7, 1.7, 0, Math.PI * 2)
                ctx.stroke()
                ctx.beginPath()
                ctx.arc(13, 13, 1.7, 0, Math.PI * 2)
                ctx.stroke()
                break
            case "undo":
                ctx.beginPath()
                ctx.arc(10, 11, 5.2, Math.PI, Math.PI * 2.1)
                ctx.stroke()
                line(ctx, 4.8, 11, 4.8, 6.6)
                line(ctx, 4.8, 11, 9.2, 11)
                break
            case "redo":
                ctx.beginPath()
                ctx.arc(10, 11, 5.2, Math.PI * 0.9, Math.PI * 2)
                ctx.stroke()
                line(ctx, 15.2, 11, 15.2, 6.6)
                line(ctx, 15.2, 11, 10.8, 11)
                break
            case "logs":
                line(ctx, 5, 6, 15, 6)
                line(ctx, 5, 10, 15, 10)
                line(ctx, 5, 14, 12, 14)
                break
            case "move":
                // Четырёхнаправленный курсор перемещения.
                line(ctx, 10, 3, 10, 17); line(ctx, 10, 3, 8.2, 5)
                line(ctx, 10, 3, 11.8, 5); line(ctx, 10, 17, 8.2, 15)
                line(ctx, 10, 17, 11.8, 15)
                line(ctx, 3, 10, 17, 10); line(ctx, 3, 10, 5, 8.2)
                line(ctx, 3, 10, 5, 11.8); line(ctx, 17, 10, 15, 8.2)
                line(ctx, 17, 10, 15, 11.8)
                break
            case "lock":
                ctx.beginPath(); ctx.arc(10, 11, 3.4, 0, Math.PI * 2); ctx.stroke()
                line(ctx, 10, 8, 10, 6.5)
                ctx.beginPath(); ctx.arc(10, 6.4, 3.2, Math.PI, Math.PI * 2); ctx.stroke()
                break
            case "more":
                ctx.fillStyle = root.ink
                for (var dot = 0; dot < 3; dot++) {
                    ctx.beginPath()
                    ctx.arc(5 + dot * 5, 10, 1.35, 0, Math.PI * 2)
                    ctx.fill()
                }
                break
            case "attach":
                // Скрепка: прикрепить файл к сообщению.
                ctx.beginPath()
                ctx.moveTo(12.5, 5.5)
                ctx.lineTo(8.2, 9.8)
                ctx.quadraticCurveTo(6.4, 11.6, 8.2, 13.4)
                ctx.quadraticCurveTo(10, 15.2, 11.8, 13.4)
                ctx.lineTo(14.6, 10.6)
                ctx.stroke()
                ctx.beginPath()
                ctx.moveTo(7.2, 10.8)
                ctx.quadraticCurveTo(5.2, 8.8, 7.2, 6.8)
                ctx.quadraticCurveTo(9.2, 4.8, 11.2, 6.8)
                ctx.lineTo(13.4, 9)
                ctx.stroke()
                break
            case "edit":
                line(ctx, 4.5, 14.5, 15.5, 14.5)
                ctx.beginPath()
                ctx.moveTo(12.8, 4.2)
                ctx.lineTo(15.2, 6.6)
                ctx.lineTo(8.2, 13.6)
                ctx.lineTo(5.5, 14.2)
                ctx.lineTo(6.2, 11.4)
                ctx.closePath()
                ctx.stroke()
                break
            case "trash":
                rounded(ctx, 6, 7.5, 8, 9, 1.2)
                ctx.stroke()
                line(ctx, 5, 7.5, 15, 7.5)
                line(ctx, 8, 5.5, 12, 5.5)
                line(ctx, 8.5, 10, 8.5, 14)
                line(ctx, 11.5, 10, 11.5, 14)
                break
            case "pin":
                // Канцелярская кнопка: закрепить запись сверху списка.
                ctx.beginPath()
                ctx.moveTo(10, 3.5)
                ctx.lineTo(13.2, 6.7)
                ctx.lineTo(11.4, 8.5)
                ctx.lineTo(14.5, 11.6)
                ctx.lineTo(12.8, 13.3)
                ctx.lineTo(9.7, 10.2)
                ctx.lineTo(7.9, 12)
                ctx.closePath()
                ctx.stroke()
                line(ctx, 9.2, 11.5, 5.5, 16.2)
                break
            case "plus":
                line(ctx, 10, 5, 10, 15)
                line(ctx, 5, 10, 15, 10)
                break
            case "sizer":
                ctx.strokeStyle = root.ink; ctx.fillStyle = root.ink
                line(ctx, 16, 12, 16, 16); line(ctx, 16, 16, 12, 16)
                line(ctx, 14, 9, 14, 14); line(ctx, 14, 14, 9, 14)
                line(ctx, 12, 6, 12, 12); line(ctx, 12, 12, 6, 12)
                break
            default:
                ctx.beginPath()
                ctx.arc(10, 10, 5.5, 0, Math.PI * 2)
                ctx.stroke()
                break
            }
        }
    }

    function line(ctx, x1, y1, x2, y2) {
        ctx.beginPath()
        ctx.moveTo(x1, y1)
        ctx.lineTo(x2, y2)
        ctx.stroke()
    }

    function rounded(ctx, x, y, w, h, r) {
        ctx.beginPath()
        ctx.moveTo(x + r, y)
        ctx.lineTo(x + w - r, y)
        ctx.quadraticCurveTo(x + w, y, x + w, y + r)
        ctx.lineTo(x + w, y + h - r)
        ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
        ctx.lineTo(x + r, y + h)
        ctx.quadraticCurveTo(x, y + h, x, y + h - r)
        ctx.lineTo(x, y + r)
        ctx.quadraticCurveTo(x, y, x + r, y)
        ctx.closePath()
    }
}
