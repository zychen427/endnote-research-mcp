using System;
using System.IO;
using System.Text;
using System.Threading;
using System.Runtime.InteropServices;
using System.Drawing;
using System.Drawing.Imaging;
using System.Windows.Automation;
using System.Collections.Generic;

public static class NativeInspect {
 delegate bool EnumProc(IntPtr hwnd, IntPtr param);
 [DllImport("user32.dll", SetLastError=true)] static extern IntPtr OpenDesktop(string name,uint flags,bool inherit,uint access);
 [DllImport("user32.dll", SetLastError=true)] static extern bool SetThreadDesktop(IntPtr desktop);
 [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
 [DllImport("user32.dll")] static extern bool EnumDesktopWindows(IntPtr desktop,EnumProc callback,IntPtr param);
 [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent,EnumProc callback,IntPtr param);
 [DllImport("user32.dll")] static extern int GetClassName(IntPtr hwnd,StringBuilder name,int capacity);
 [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hwnd,uint message,IntPtr wparam,IntPtr lparam);
 [DllImport("user32.dll")] static extern IntPtr GetParent(IntPtr hwnd);
 [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
 [DllImport("user32.dll")] static extern int GetWindowText(IntPtr hwnd,StringBuilder text,int capacity);
 [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd,out RECT rect);
 [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr hwnd,IntPtr hdc,uint flags);
 [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
 [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hwnd,int command);
 [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
 [StructLayout(LayoutKind.Sequential)] struct RECT { public int Left,Top,Right,Bottom; }
 static string Clean(string value) {return (value??"").Replace("\t"," ").Replace("\r"," ").Replace("\n"," ");}
 public static string CloseLibrary(int pid,string expectedLibrary) {
  string result=null;
  IntPtr desktop=OpenDesktop("Default",0,false,0x01FF);
  if(desktop==IntPtr.Zero)throw new Exception("OpenDesktop failed");
  var thread=new Thread(()=>{
   try {
    if(!SetThreadDesktop(desktop))throw new Exception("SetThreadDesktop failed");
    IntPtr main=IntPtr.Zero;
    EnumDesktopWindows(desktop,(h,p)=>{uint candidate;GetWindowThreadProcessId(h,out candidate);var title=new StringBuilder(1024);GetWindowText(h,title,1024);if(candidate==pid&&title.ToString().StartsWith("EndNote"))main=h;return true;},IntPtr.Zero);
    if(main==IntPtr.Zero)throw new Exception("The requested library is not active");
    IntPtr active=IntPtr.Zero;
    EnumChildWindows(main,(h,p)=>{var c=new StringBuilder(256);GetClassName(h,c,256);if(c.ToString()=="MDIClient")active=SendMessage(h,0x0229,IntPtr.Zero,IntPtr.Zero);return true;},IntPtr.Zero);
    var caption=new StringBuilder(1024);GetWindowText(active,caption,1024);
    if(active==IntPtr.Zero||!String.Equals(caption.ToString(),expectedLibrary,StringComparison.OrdinalIgnoreCase))throw new Exception("An editor or another document is active; return to the library window before closing.");
    // WM_CLOSE lets EndNote save and run its normal close handler; it never kills the process.
    SendMessage(active,0x0010,IntPtr.Zero,IntPtr.Zero);
    result="native_close_requested";
   }catch(Exception e){result="ERROR: "+e.Message;}
  });
  thread.SetApartmentState(ApartmentState.STA);thread.Start();
  if(!thread.Join(30000))throw new Exception("EndNote close is waiting for a dialog; handle its save/confirmation prompt and retry.");
  CloseDesktop(desktop);
  if(result==null||result.StartsWith("ERROR:"))throw new Exception(result??"No native close result");
  return result;
 }
 static List<AutomationElement> NativeNodes(IntPtr main,string output) {
  var result=new List<AutomationElement>();
  var controls=new StringBuilder();
  IntPtr scope=main;
  EnumChildWindows(main,(h,p)=>{var c=new StringBuilder(256);GetClassName(h,c,c.Capacity);if(c.ToString()=="MDIClient"){var active=SendMessage(h,0x0229,IntPtr.Zero,IntPtr.Zero);if(active!=IntPtr.Zero)scope=active;}return true;},IntPtr.Zero);
  // The PDF viewer's UI provider can hang. Query only the native tree/list controls.
  EnumChildWindows(scope,(h,p)=>{
   var cls=new StringBuilder(256);GetClassName(h,cls,cls.Capacity);
   RECT r;GetWindowRect(h,out r);
   controls.AppendLine(h+"\t"+cls.ToString()+"\t"+r.Left+","+r.Top+","+r.Right+","+r.Bottom);
   bool groupPane=cls.ToString()=="AfxWnd140su" && r.Right-r.Left<220 && r.Bottom-r.Top>100 && r.Left<600;
   bool references=cls.ToString()=="SysListView32" && r.Right-r.Left>500 && r.Left<600;
   if(cls.ToString()=="SysTreeView32" || references || groupPane) {
    var root=AutomationElement.FromHandle(h);
    var items=root.FindAll(TreeScope.Descendants,Condition.TrueCondition);
    for(int i=0;i<items.Count;i++) result.Add(items[i]);
   }
   return true;
  },IntPtr.Zero);
  Directory.CreateDirectory(output);File.WriteAllText(Path.Combine(output,"native-controls.tsv"),controls.ToString(),new UTF8Encoding(false));
  return result;
 }
 public static string Run(int pid,string expectedLibrary,string output,string groupName) {
  string result=null;
  IntPtr desktop=OpenDesktop("Default",0,false,0x01FF);
  if(desktop==IntPtr.Zero) throw new Exception("OpenDesktop failed: "+Marshal.GetLastWin32Error());
  var thread=new Thread(()=>{
   try {
    if(!SetThreadDesktop(desktop)) throw new Exception("SetThreadDesktop failed: "+Marshal.GetLastWin32Error());
    SetThreadDpiAwarenessContext(new IntPtr(-4));
    IntPtr main=IntPtr.Zero;
    string caption="";
    EnumDesktopWindows(desktop,(h,p)=>{
     uint candidate; GetWindowThreadProcessId(h,out candidate);
     var title=new StringBuilder(1024); GetWindowText(h,title,title.Capacity);
     if(candidate==pid && title.ToString().StartsWith("EndNote")) { main=h;caption=title.ToString(); }
     return true;
    },IntPtr.Zero);
    if(main==IntPtr.Zero) throw new Exception("EndNote main window not found.");
    IntPtr active=IntPtr.Zero;
    EnumChildWindows(main,(h,p)=>{var c=new StringBuilder(256);GetClassName(h,c,256);if(c.ToString()=="MDIClient")active=SendMessage(h,0x0229,IntPtr.Zero,IntPtr.Zero);return true;},IntPtr.Zero);
    var activeCaption=new StringBuilder(1024);GetWindowText(active,activeCaption,1024);
    if(active==IntPtr.Zero || !String.Equals(activeCaption.ToString(),expectedLibrary,StringComparison.OrdinalIgnoreCase))
     throw new Exception("Expected native library is not the active document: "+activeCaption);
    bool scrollOnly=groupName=="__scroll_bottom__";
    if(scrollOnly) {
     EnumChildWindows(main,(h,p)=>{
      var cls=new StringBuilder(256);GetClassName(h,cls,cls.Capacity);
      RECT r;GetWindowRect(h,out r);
      if(cls.ToString()=="AfxWnd140su" && r.Left<300 && r.Right-r.Left>180 && r.Right-r.Left<300 && r.Bottom-r.Top>500) {
       bool header=false;
       EnumChildWindows(h,(child,unused)=>{var c=new StringBuilder(256);GetClassName(child,c,c.Capacity);if(c.ToString()=="SysHeader32"&&GetParent(child)==h)header=true;return true;},IntPtr.Zero);
       if(header)SendMessage(h,0x0115,new IntPtr(7),IntPtr.Zero);
      }
      return true;
     },IntPtr.Zero);
     Thread.Sleep(200);
    }
    if(!String.IsNullOrEmpty(groupName) && !scrollOnly) {
     ShowWindow(main,9); SetForegroundWindow(main);
     var nodes=NativeNodes(main,output);
     AutomationElement match=null;
     for(int i=0;i<nodes.Count;i++) {
      var e=nodes[i];
      if(e.Current.ControlType==ControlType.TreeItem && e.Current.Name.StartsWith(groupName)) {
       if(match!=null) throw new Exception("Ambiguous native group name.");
       match=e;
      }
     }
     if(match==null) throw new Exception("Requested native group was not found. Expand its group set and retry.");
     if(match.Current.IsOffscreen) {
      object scroll;
      if(match.TryGetCurrentPattern(ScrollItemPattern.Pattern,out scroll)) ((ScrollItemPattern)scroll).ScrollIntoView();
      Thread.Sleep(150);
     }
     if(match.Current.IsOffscreen) throw new Exception("Requested native group is offscreen; expand its group set and retry.");
     object selection;
     if(!match.TryGetCurrentPattern(SelectionItemPattern.Pattern,out selection))
      throw new Exception("Native group does not support SelectionItemPattern; no pointer input will be used.");
     ((SelectionItemPattern)selection).Select();
     Thread.Sleep(450);
    }
    var all=NativeNodes(main,output);
    var text=new StringBuilder("name\ttype\tclass\thandle\toffscreen\trect\n");
    for(int i=0;i<all.Count;i++) {
     var e=all[i];
     try {if(!String.IsNullOrEmpty(e.Current.Name)) text.AppendLine(Clean(e.Current.Name)+"\t"+e.Current.ControlType.ProgrammaticName+"\t"+e.Current.ClassName+"\t"+e.Current.NativeWindowHandle+"\t"+e.Current.IsOffscreen+"\t"+e.Current.BoundingRectangle.ToString());}
     catch(ElementNotAvailableException){}
    }
    Directory.CreateDirectory(output);
    File.WriteAllText(Path.Combine(output,"native-ui.tsv"),text.ToString(),new UTF8Encoding(false));
    File.WriteAllText(Path.Combine(output,"native-caption.txt"),caption,new UTF8Encoding(false));
    RECT rect; if(!GetWindowRect(main,out rect)) throw new Exception("GetWindowRect failed");
    using(var bitmap=new Bitmap(rect.Right-rect.Left,rect.Bottom-rect.Top))
    using(var graphics=Graphics.FromImage(bitmap)) {
     var hdc=graphics.GetHdc();
     bool ok; try {ok=PrintWindow(main,hdc,2);} finally {graphics.ReleaseHdc(hdc);}
     if(!ok) throw new Exception("PrintWindow failed");
     bitmap.Save(Path.Combine(output,"native-preview.png"),ImageFormat.Png);
    }
    result=caption;
   } catch(Exception e) {result="ERROR: "+e.ToString();}
  });
  thread.SetApartmentState(ApartmentState.STA);thread.Start();
  if(!thread.Join(45000)) throw new Exception("Native inspection timed out.");
  CloseDesktop(desktop);
  if(result==null || result.StartsWith("ERROR:")) throw new Exception(result??"No native result");
  return result;
 }
}
