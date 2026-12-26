/* font_hook_test.exe - does a2qlinux/bin/version.dll make Wine's dwrite.dll refuse IDWriteFontFace5?
 *
 * Imports VERSION.dll and DWrite.dll like Questlog.exe, and asks the first
 * font face of the system collection for its interfaces the way Chromium's
 * font code does. Prints "face5 yes|no, face3 yes|no, own use yes|no":
 * face3 is an interface that must stay; own use is a call in which dwrite
 * asks for IDWriteFontFace5 itself, which must go on working. Run by
 * bridge/tests/run_font_hook_test.py, with --type=... as Chromium's child
 * processes have it. */
#define COBJMACROS
#include <initguid.h>
#include <windows.h>
#include <dwrite_3.h>
#include <stdio.h>

static const char *yes(HRESULT hr, void *object)
{
    return SUCCEEDED(hr) && object ? "yes" : "no";
}

int main(void)
{
    IDWriteFactory3 *factory = NULL;
    IDWriteFontCollection1 *fonts = NULL;
    IDWriteFontFamily1 *family = NULL;
    IDWriteFont3 *font = NULL;
    IDWriteFontFace3 *face = NULL;
    IDWriteFontFace3 *face3 = NULL;
    IDWriteFontFace5 *face5 = NULL;
    IDWriteFontFaceReference *reference = NULL;
    IDWriteFontFaceReference1 *reference1 = NULL;
    IDWriteFontFace5 *again = NULL;
    IDWriteFontFile *file = NULL;
    UINT32 count = 1;
    HRESULT hr5, hr3, hr;
    DWORD handle;

    printf("version.dll answers: %s\n",
           GetFileVersionInfoSizeW(L"C:\\windows\\system32\\kernel32.dll", &handle) ? "yes" : "no");
    if (FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_ISOLATED, &IID_IDWriteFactory3, (IUnknown **)&factory))
        || FAILED(IDWriteFactory3_GetSystemFontCollection(factory, FALSE, &fonts, FALSE))
        || FAILED(IDWriteFontCollection1_GetFontFamily(fonts, 0, &family))
        || FAILED(IDWriteFontFamily1_GetFont(family, 0, &font))
        || FAILED(IDWriteFont3_CreateFontFace(font, &face))) {
        printf("no font face to ask\n");
        fflush(stdout);
        ExitProcess(1);
    }
    hr5 = IDWriteFontFace3_QueryInterface(face, &IID_IDWriteFontFace5, (void **)&face5);
    hr3 = IDWriteFontFace3_QueryInterface(face, &IID_IDWriteFontFace3, (void **)&face3);
    hr = IDWriteFontFace3_GetFiles(face, &count, &file);
    if (SUCCEEDED(hr))
        hr = IDWriteFactory3_CreateFontFaceReference_1(factory, file, IDWriteFontFace3_GetIndex(face),
                                                     DWRITE_FONT_SIMULATIONS_NONE, &reference);
    if (SUCCEEDED(hr))
        hr = IDWriteFontFaceReference_QueryInterface(reference, &IID_IDWriteFontFaceReference1, (void **)&reference1);
    if (SUCCEEDED(hr))
        hr = IDWriteFontFaceReference1_CreateFontFace(reference1, &again);
    printf("face5 %s, face3 %s, own use %s\n", yes(hr5, face5), yes(hr3, face3), yes(hr, again));
    fflush(stdout);
    ExitProcess(0);   /* returning from the entry point ends only this thread; version.dll has its own */
}
