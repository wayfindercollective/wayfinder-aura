// A game-like Windows window for run.sh proton: chat text arrives as WM_CHAR or by
// Ctrl+V, and keys are also polled once per frame, as games do. Reports as JSON.
#define UNICODE
#include <windows.h>
#include <stdio.h>
static wchar_t buf[8192]; static int n, enters, pollEnter, pollV, pasted, prevE, prevV; static const char *out; static int fps=30;
static void utf8(FILE *f,const wchar_t*s){char b[32768];int k=WideCharToMultiByte(CP_UTF8,0,s,-1,b,sizeof b,0,0);for(int i=0;i<k-1;i++){unsigned char c=b[i];if(c=='"'||c=='\\')fprintf(f,"\\%c",c);else if(c<32)fprintf(f,"\\u%04x",c);else fputc(c,f);}}
static void dump(void){char t[600];snprintf(t,600,"%s.tmp",out);FILE*f=fopen(t,"wb");if(!f)return;buf[n]=0;fprintf(f,"{\"text\":\"");utf8(f,buf);fprintf(f,"\",\"enter\":%d,\"poll_enter\":%d,\"poll_paste\":%d,\"pastes\":%d}",enters,pollEnter,pollV,pasted);fclose(f);MoveFileExA(t,out,MOVEFILE_REPLACE_EXISTING);}
static LRESULT CALLBACK P(HWND h,UINT m,WPARAM w,LPARAM l){
 if(m==WM_CHAR){ if(w=='\r')enters++; else if(w==27){n=0;enters=pollEnter=pollV=pasted=0;} else if(w>=32&&n<8000)buf[n++]=(wchar_t)w; dump(); return 0;}
 if(m==WM_KEYDOWN&&w=='V'&&(GetKeyState(VK_CONTROL)&0x8000)){ if(OpenClipboard(h)){HANDLE d=GetClipboardData(CF_UNICODETEXT);if(d){wchar_t*s=GlobalLock(d);while(s&&*s&&n<8000)buf[n++]=*s++;GlobalUnlock(d);pasted++;}CloseClipboard();} dump(); return 0;}
 if(m==WM_TIMER){int e=!!(GetAsyncKeyState(VK_RETURN)&0x8000),v=(GetAsyncKeyState(VK_CONTROL)&0x8000)&&(GetAsyncKeyState('V')&0x8000);if(e&&!prevE){pollEnter++;dump();}if(v&&!prevV){pollV++;dump();}prevE=e;prevV=v;return 0;}
 if(m==WM_DESTROY){PostQuitMessage(0);return 0;} return DefWindowProc(h,m,w,l);}
int main(int c,char**v){out=v[1];if(c>2)fps=atoi(v[2]);WNDCLASS k={0};k.lpfnWndProc=P;k.hInstance=GetModuleHandle(0);k.lpszClassName=L"AG";k.hbrBackground=(HBRUSH)6;RegisterClass(&k);
 HWND h=CreateWindow(L"AG",L"AuraGameProton",WS_POPUP|WS_VISIBLE,0,0,1280,800,0,0,k.hInstance,0);SetForegroundWindow(h);SetFocus(h);SetTimer(h,1,1000/fps,0);dump();MSG m;while(GetMessage(&m,0,0,0)){TranslateMessage(&m);DispatchMessage(&m);}return 0;}
