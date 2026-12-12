#pragma once

#include <windows.h>

namespace beamto {

struct ShellCopy {
    const wchar_t* menu;
    const wchar_t* open;
    const wchar_t* pair;
    const wchar_t* error;
};

inline ShellCopy shell_copy(LANGID language = GetThreadUILanguage()) {
    switch (PRIMARYLANGID(language)) {
    case LANG_GERMAN:
        return {L"Mit Beamer senden",
                L"\u00d6ffne Beamer und versuche erneut zu senden",
                L"Kopple einen Computer in Beamer und versuche es erneut.",
                L"Senden mit Beamer fehlgeschlagen"};
    case LANG_SPANISH:
        return {L"Enviar con Beamer",
                L"Abre Beamer y vuelve a intentar el env\u00edo",
                L"Empareja un ordenador en Beamer y vuelve a intentarlo.",
                L"No se pudo enviar con Beamer"};
    case LANG_FRENCH:
        return {L"Envoyer avec Beamer",
                L"Ouvrez Beamer, puis r\u00e9essayez l\u2019envoi",
                L"Jumelez un ordinateur dans Beamer, puis r\u00e9essayez.",
                L"Impossible d\u2019envoyer avec Beamer"};
    case LANG_ITALIAN:
        return {L"Invia con Beamer",
                L"Apri Beamer e riprova a inviare",
                L"Abbina un computer in Beamer, poi riprova.",
                L"Impossibile inviare con Beamer"};
    case LANG_PORTUGUESE:
        if (SUBLANGID(language) != SUBLANG_PORTUGUESE_BRAZILIAN) break;
        return {L"Enviar com o Beamer",
                L"Abra o Beamer e tente enviar novamente",
                L"Pareie um computador no Beamer e tente novamente.",
                L"N\u00e3o foi poss\u00edvel enviar com o Beamer"};
    case LANG_RUSSIAN:
        return {L"\u041e\u0442\u043f\u0440\u0430\u0432\u0438\u0442\u044c \u0447\u0435\u0440\u0435\u0437 Beamer",
                L"\u041e\u0442\u043a\u0440\u043e\u0439\u0442\u0435 Beamer \u0438 \u043f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u0435 \u043e\u0442\u043f\u0440\u0430\u0432\u043a\u0443",
                L"\u0421\u043e\u043f\u0440\u044f\u0433\u0438\u0442\u0435 \u043a\u043e\u043c\u043f\u044c\u044e\u0442\u0435\u0440 \u0432 Beamer \u0438 \u043f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u0435 \u043f\u043e\u043f\u044b\u0442\u043a\u0443.",
                L"\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043e\u0442\u043f\u0440\u0430\u0432\u0438\u0442\u044c \u0447\u0435\u0440\u0435\u0437 Beamer"};
    case LANG_TURKISH:
        return {L"Beamer ile g\u00f6nder",
                L"Beamer\u2019\u0131 a\u00e7\u0131p yeniden g\u00f6ndermeyi deneyin",
                L"Beamer\u2019da bir bilgisayar e\u015fle\u015ftirin ve yeniden deneyin.",
                L"Beamer ile g\u00f6nderilemedi"};
    case LANG_CHINESE:
        if (SUBLANGID(language) != SUBLANG_CHINESE_SIMPLIFIED &&
            SUBLANGID(language) != SUBLANG_CHINESE_SINGAPORE) break;
        return {L"\u4f7f\u7528 Beamer \u53d1\u9001",
                L"\u6253\u5f00 Beamer\uff0c\u7136\u540e\u91cd\u8bd5\u53d1\u9001",
                L"\u8bf7\u5728 Beamer \u4e2d\u914d\u5bf9\u4e00\u53f0\u7535\u8111\uff0c\u7136\u540e\u91cd\u8bd5\u3002",
                L"\u65e0\u6cd5\u4f7f\u7528 Beamer \u53d1\u9001"};
    }
    return {L"Send with Beamer",
                L"Open Beamer, then try sending again",
                L"Pair a computer in Beamer, then try again.",
                L"Couldn\u2019t send with Beamer"};
}

} // namespace beamto
