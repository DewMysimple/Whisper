!macro NSIS_HOOK_PREINSTALL
  IfFileExists "$EXEDIR\_internal\models\qwen3-asr-1.7b\*.safetensors" 0 release_model_missing
  IfFileExists "$EXEDIR\_internal\models\qwen3-asr-0.6b\*.safetensors" 0 release_model_missing
  IfFileExists "$EXEDIR\_internal\models\qwen3-forced-aligner-0.6b\*.safetensors" release_model_found
release_model_missing:
  MessageBox MB_ICONSTOP|MB_OK "Whisper offline model pack is missing. Keep the complete _internal\models directory beside setup and run setup again."
  Abort
release_model_found:
  IfFileExists "$EXEDIR\_internal\distribution\MicrosoftEdgeWebView2RuntimeInstallerX64.exe" release_webview_found
  MessageBox MB_ICONSTOP|MB_OK "Whisper WebView2 offline installer is missing. Keep the complete _internal directory beside setup and run setup again."
  Abort
release_webview_found:
  ExecWait '"$EXEDIR\_internal\distribution\MicrosoftEdgeWebView2RuntimeInstallerX64.exe" /silent /install' $0
  IntCmp $0 0 release_webview_ready release_webview_failed release_webview_failed
release_webview_failed:
  MessageBox MB_ICONSTOP|MB_OK "Microsoft WebView2 Runtime installation failed with exit code $0."
  Abort
release_webview_ready:
!macroend

!macro NSIS_HOOK_POSTINSTALL
  CreateDirectory "$INSTDIR\_internal\models"
  CopyFiles /SILENT "$EXEDIR\_internal\models\*.*" "$INSTDIR\_internal\models"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  RMDir /r "$INSTDIR\_internal\models\qwen3-asr-1.7b"
  RMDir /r "$INSTDIR\_internal\models\qwen3-asr-0.6b"
  RMDir /r "$INSTDIR\_internal\models\qwen3-forced-aligner-0.6b"
  RMDir "$INSTDIR\_internal\models"
!macroend
