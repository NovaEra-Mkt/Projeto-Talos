' ============================================================================
'  Hermes - launcher SEM janela de console (oculto)
'  Use este arquivo (duplo clique ou um atalho para ele) para abrir o app
'  sem o Prompt. Apenas a janela do Hermes aparece; o Chrome sobe minimizado.
'
'  Para ver os logs de inicializacao (debug), use o talos-app.bat.
'
'  Observacao: a pasta e descoberta em tempo de execucao (ScriptFullName),
'  para nao depender de acentos no caminho (ROBOS) dentro deste arquivo.
'
'  Portabilidade: o pythonw.exe NAO e mais um caminho fixo (cada conta/PC
'  instala o Python num lugar diferente). Resolvemos via PATH (sh.Run resolve
'  "pythonw.exe" sozinho se o Python foi instalado com "Add to PATH", que e
'  a opcao padrao do instalador oficial). Se falhar, avisa o usuario.
' ============================================================================
Dim sh, fso, pasta, script
Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

pasta  = fso.GetParentFolderName(WScript.ScriptFullName)
script = pasta & "\talos_app.py"

sh.CurrentDirectory = pasta

On Error Resume Next
Err.Clear
' 0 = janela oculta | False = nao espera o processo terminar
sh.Run "pythonw.exe """ & script & """", 0, False
If Err.Number <> 0 Then
    Err.Clear
    MsgBox "Nao encontrei o Python (pythonw.exe) neste computador." & vbCrLf & vbCrLf & _
           "Instale o Python em python.org marcando a opcao 'Add python.exe to PATH' " & _
           "durante a instalacao, e abra o Hermes novamente." & vbCrLf & vbCrLf & _
           "(Ou use o talos-app.bat para ver a mensagem de erro completa.)", _
           vbExclamation, "Hermes - Python nao encontrado"
End If
On Error Goto 0
