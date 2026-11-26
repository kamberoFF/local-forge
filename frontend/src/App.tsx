import WorkspaceShell from './features/chat/WorkspaceShell';
import { ChatProvider } from './features/chat/chat-context';
import { UploadProvider } from './features/documents/upload-context';
import { Router } from './router';
import './App.css';

export default function App() {
  return (
    <UploadProvider>
      <ChatProvider>
        <Router>
          {(props) => <WorkspaceShell>{props.children}</WorkspaceShell>}
        </Router>
      </ChatProvider>
    </UploadProvider>
  );
}
