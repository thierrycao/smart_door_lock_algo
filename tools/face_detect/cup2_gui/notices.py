"""Four visible business notices, independent of audio playback and throttling."""
from PySide6 import QtCore, QtWidgets as Q


class NoticeCard(Q.QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('businessNotice')
        self.setProperty('tone', 'idle')
        layout = Q.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.message = Q.QLabel('暂无提示')
        self.message.setAlignment(QtCore.Qt.AlignCenter)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.setMinimumHeight(64)
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear)

    def show_notice(self, text, tone):
        self.message.setText(text)
        if self.property('tone') != tone:
            self.setProperty('tone', tone)
            self.style().unpolish(self)
            self.style().polish(self)
            self.message.style().unpolish(self.message)
            self.message.style().polish(self.message)
        self.update()
        # A continuing condition renews the notice. A different one replaces it
        # immediately; a one-shot event expires after three seconds.
        self.timer.start(3000)

    def clear(self):
        self.timer.stop()
        self.message.setText('暂无提示')
        self.setProperty('tone', 'idle')
        self.style().unpolish(self)
        self.style().polish(self)
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.update()


class BusinessNotices(Q.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('businessNotices')
        layout = Q.QGridLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setHorizontalSpacing(8)
        self.cards = {}
        for column, (key, title) in enumerate((('abnormal','异常播报'), ('register','注册播报'),
                                               ('fake','假体播报'), ('recognize','识别播报'))):
            label = Q.QLabel(title)
            label.setObjectName('noticeHeading')
            label.setAlignment(QtCore.Qt.AlignCenter)
            layout.addWidget(label, 0, column)
            card = NoticeCard(self)
            card.setAccessibleName(title)
            layout.addWidget(card, 1, column)
            layout.setColumnStretch(column, 1)
            self.cards[key] = card

    def show_notice(self, category, text, tone='neutral'):
        self.cards[category].show_notice(text, tone)

    def reset(self):
        for card in self.cards.values():
            card.clear()
