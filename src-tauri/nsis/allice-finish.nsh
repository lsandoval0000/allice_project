; Allice finish-page GPU offer.
;
; Delivered through bundle.windows.nsis.installerHooks, so the bundler includes this file at
; installer.nsi:35-37 — global scope, BEFORE ${MAINBINARYNAME} is defined and before any page
; macro. Therefore only !define/Var/!macro live at this level; everything that mentions
; ${MAINBINARYNAME} or ${ALLICE_PAYLOAD_VERSION} sits inside a function body, which expands at the
; fork's `!insertmacro ALLICE_GPU_FINISH_PAGE` (immediately before `!insertmacro MUI_PAGE_FINISH`).
;
; The payload is never embedded in the setup: the finish page only offers to start the installed
; app once with `--gpu-setup "<dir>"`, and the app runs the existing install_cuda() job with the
; payload folder that sits beside the setup.
;
; Uninstall cleanup (the second contract in this file): the fork's Section Uninstall inserts
; `NSIS_HOOK_POSTUNINSTALL` at installer.nsi:938-939 (upstream tauri-cli-v2.12.4's own call site,
; installer.nsi:3377-3378 in the generated copy), and that macro below deletes
; `$APPDATA\Allice\payload` — every version and family of the per-user CUDA runtime the app copied
; there, ALLICE_PAYLOAD_MB of re-downloadable bytes. An uninstaller that leaves 2.4 GB of runtime on
; disk only to make the next install fetch the same bytes again is not doing its job. The rest of
; the data home is deliberately preserved: `settings.json`, `allice.db` and `models\` are the user's
; own state, worth more than the disk they occupy, and no uninstaller should delete them. One known
; limitation, stated rather than hidden: the hook only knows the default data home
; (`%APPDATA%\Allice`), so a run that relocated it through the data-dir override keeps its payload
; wherever that override pointed — the uninstaller has no way to see that choice.

!define ALLICE_PAYLOAD_VERSION "1"   ; mirrors core/allice_core/voice/payload.py:80 PAYLOAD_VERSION
!define ALLICE_PAYLOAD_MB "2474"     ; mirrors core/allice_core/voice/payload.py:94 CUDA_PAYLOAD_MB

Var AlliceGpuBox       ; HWND of the GPU checkbox; "0" when the page offered no checkbox
Var AlliceGpuChecked   ; BM_GETCHECK result read in the click handler and in LEAVE

!macro ALLICE_GPU_FINISH_PAGE

  ; MUI declares $mui.FinishPage.Run only when Pages\Finish.nsh is inserted (Finish.nsh:45-48),
  ; which happens after this macro expands. Declare it first through MUI's own guard so the click
  ; handler below can reference it, and MUI then skips the duplicate declaration.
  !ifdef MUI_FINISHPAGE_RUN
    !ifndef MUI_FINISHPAGE_RUN_VARIABLES
      !define MUI_FINISHPAGE_RUN_VARIABLES
      Var mui.FinishPage.Run
    !endif
  !endif

  ; Consumed by the FIRST page macro that sees them — that is why these two live here and not in
  ; the hook file's global scope.
  !define MUI_PAGE_CUSTOMFUNCTION_SHOW  AlliceGpuFinishShow
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE AlliceGpuFinishLeave

  ; Custom SHOW runs after every MUI control exists and immediately before nsDialogs::Show, so a
  ; third control created here is visible on the page (Finish.nsh:420-433).
  Function AlliceGpuFinishShow
    StrCpy $AlliceGpuBox 0

    ; (1) Already installed: mirrors cuda_state() — the marker AND the nvidia tree, together
    ;     (payload.py:213-242). A stale marker alone must not hide a missing tree.
    ${If} ${FileExists} "$APPDATA\Allice\payload\cuda\${ALLICE_PAYLOAD_VERSION}\.complete"
    ${AndIf} ${FileExists} "$APPDATA\Allice\payload\cuda\${ALLICE_PAYLOAD_VERSION}\nvidia\cublas\bin\cublas64_12.dll"
      ${NSD_CreateLabel} 120u 130u 195u 20u "GPU acceleration is already installed."
      Pop $0

    ; (2) The payload travels beside the setup: <source>/<version>/manifest.json is what
    ;     payload_source()/load_manifest() look for (payload.py:162-177,245-272).
    ${ElseIf} ${FileExists} "$EXEDIR\payload\${ALLICE_PAYLOAD_VERSION}\manifest.json"
      ${NSD_CreateCheckbox} 120u 130u 195u 10u "Add GPU acceleration (${ALLICE_PAYLOAD_MB} MB)"
      Pop $AlliceGpuBox
      ${NSD_OnClick} $AlliceGpuBox AlliceGpuOnClick
      ${NSD_CreateLabel} 120u 142u 195u 20u "Copied from the payload folder next to this setup, with per-file verification, once Allice starts."
      Pop $0

    ; (3) Nothing to offer: name the exact file that was looked for and the way back.
    ${Else}
      ${NSD_CreateLabel} 120u 130u 195u 30u "GPU acceleration is unavailable: payload\${ALLICE_PAYLOAD_VERSION}\manifest.json was not found next to this setup. You can add it later in Settings > Voice."
      Pop $0
    ${EndIf}
  FunctionEnd

  Function AlliceGpuOnClick
    SendMessage $AlliceGpuBox ${BM_GETCHECK} 0 0 $AlliceGpuChecked
    ${If} $AlliceGpuChecked = ${BST_CHECKED}
      ; The finish page already offers "Run Allice" (RunMainBinary). Starting both would launch
      ; Allice twice; ours is the launch that carries --gpu-setup, so force RUN off.
      SendMessage $mui.FinishPage.Run ${BM_SETCHECK} ${BST_UNCHECKED} 0
    ${EndIf}
  FunctionEnd

  ; Custom LEAVE runs before MUI honours the RUN box (Finish.nsh:456-490).
  Function AlliceGpuFinishLeave
    ${If} $AlliceGpuBox == 0
      Return
    ${EndIf}
    SendMessage $AlliceGpuBox ${BM_GETCHECK} 0 0 $AlliceGpuChecked
    ${If} $AlliceGpuChecked = ${BST_CHECKED}
      ; Exec, not nsis_tauri_utils::RunAsUser: a currentUser install is not elevated, so Exec
      ; starts Allice at the same integrity level and lets the app seed its own environment.
      Exec '"$INSTDIR\${MAINBINARYNAME}.exe" --gpu-setup "$EXEDIR\payload"'
    ${EndIf}
  FunctionEnd

!macroend

; ---------------------------------------------------------------- uninstall cleanup

!macro NSIS_HOOK_POSTUNINSTALL

  ; The payload belongs to this user's profile, so resolve $APPDATA in the current-user context —
  ; the same SetShellVarContext the fork uses before it deletes $APPDATA\${BUNDLEID}.
  SetShellVarContext current

  ; An app update runs this same uninstaller with /UPDATE and copies no payload back, so deleting
  ; the tree there would charge every patch a full re-download of ALLICE_PAYLOAD_MB. Only a real
  ; uninstall cleans it; the guard is the template's own ($UpdateMode <> 1 at installer.nsi:923).
  ${If} $UpdateMode <> 1
    ; Plain RMDir /r: it removes the whole tree, and on a path that does not exist it is already a
    ; silent no-op (NSIS only sets the error flag), so an existence check here would change nothing.
    RMDir /r "$APPDATA\Allice\payload"
  ${EndIf}

!macroend
