!include nsDialogs.nsh
!include LogicLib.nsh

Var BVDataRoot
Var BVDataInput
Var BVDataBrowse
Var BVDataLocked

Page custom BVStorageCreate BVStorageLeave

Function BVLoadStorage
  StrCpy $BVDataLocked 0
  StrCpy $BVDataRoot "$DOCUMENTS\BV4CAM Data"
  IfFileExists "$LOCALAPPDATA\com.emage.bv4cam\storage-location.txt" 0 legacy
    FileOpen $0 "$LOCALAPPDATA\com.emage.bv4cam\storage-location.txt" r
    FileReadUTF16LE $0 $BVDataRoot
    FileClose $0
    StrCpy $BVDataLocked 1
    Return
  legacy:
  IfFileExists "$LOCALAPPDATA\com.emage.bv4cam\data\config.json" 0 done
    StrCpy $BVDataRoot "$LOCALAPPDATA\com.emage.bv4cam\data"
    StrCpy $BVDataLocked 1
  done:
FunctionEnd

Function BVStorageBrowse
  nsDialogs::SelectFolderDialog "Choose the BV 4CAM data folder" "$BVDataRoot"
  Pop $0
  ${If} $0 != error
    StrCpy $BVDataRoot $0
    ${NSD_SetText} $BVDataInput $BVDataRoot
  ${EndIf}
FunctionEnd

Function BVStorageCreate
  Call BVLoadStorage
  IfSilent 0 +2
    Abort
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 0 100% 38u "History, inference frames, snapshots, recordings, settings and logs will be stored together in this folder. Choose a drive with enough free space."
  Pop $0
  ${NSD_CreateDirRequest} 0 48u 78% 14u "$BVDataRoot"
  Pop $BVDataInput
  ${NSD_CreateBrowseButton} 80% 48u 20% 14u "Browse..."
  Pop $BVDataBrowse
  ${NSD_OnClick} $BVDataBrowse BVStorageBrowse
  ${If} $BVDataLocked == 1
    EnableWindow $BVDataInput 0
    EnableWindow $BVDataBrowse 0
    ${NSD_CreateLabel} 0 78u 100% 38u "Existing workstation data was found. This update preserves its location and does not move, replace or delete your data."
    Pop $0
  ${EndIf}
  nsDialogs::Show
FunctionEnd

Function BVStorageValidate
  System::Call 'shlwapi::PathIsRelativeW(w "$BVDataRoot") i.r0'
  ${If} $BVDataRoot == ""
  ${OrIf} $0 != 0
    MessageBox MB_ICONSTOP "Choose an absolute data folder on this PC."
    Abort
  ${EndIf}
  ClearErrors
  CreateDirectory "$BVDataRoot"
  GetTempFileName $0 "$BVDataRoot"
  ${If} ${Errors}
    MessageBox MB_ICONSTOP "Cannot write to the selected folder. Choose a writable drive with available space."
    Abort
  ${EndIf}
  Delete "$0"
FunctionEnd

Function BVStorageLeave
  ${NSD_GetText} $BVDataInput $BVDataRoot
  Call BVStorageValidate
FunctionEnd

!macro NSIS_HOOK_PREINSTALL
  ${If} $BVDataRoot == ""
    Call BVLoadStorage
  ${EndIf}
  Call BVStorageValidate
!macroend

!macro NSIS_HOOK_POSTINSTALL
  CreateDirectory "$LOCALAPPDATA\com.emage.bv4cam"
  ClearErrors
  FileOpen $0 "$LOCALAPPDATA\com.emage.bv4cam\storage-location.txt" w
  FileWriteUTF16LE /BOM $0 "$BVDataRoot"
  FileClose $0
  ${If} ${Errors}
    MessageBox MB_ICONSTOP "Could not save the workstation storage location. Run setup again before starting BV 4CAM."
    Abort
  ${EndIf}

  ReadEnvStr $0 "BV4CAM_OFFLINE_SETUP"
  ${If} $0 == "1"
    DetailPrint "Preparing offline inspection models. This may take several minutes."
    IfFileExists "$EXEDIR\Runtime\python\3.12\python.exe" 0 offline_failed
    IfFileExists "$EXEDIR\Runtime\install_runtime.py" 0 offline_failed
    ExecWait '"$EXEDIR\Runtime\python\3.12\python.exe" -I "$EXEDIR\Runtime\install_runtime.py" --data "$BVDataRoot\." --log' $0
    StrCmp $0 "0" offline_done
    offline_failed:
    IfSilent offline_done
    MessageBox MB_ICONEXCLAMATION "Offline model setup could not finish. See logs\offline-runtime-setup.log in the selected data folder. Keep the full download together and use Repair-ML-Windows.cmd to retry."
    offline_done:
  ${EndIf}
!macroend
