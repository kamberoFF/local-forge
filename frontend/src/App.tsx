import WorkspaceShell from './features/chat/WorkspaceShell';
import { ChatProvider } from './features/chat/chat-context';
import { UploadProvider } from './features/documents/upload-context';
import { DocumentWorkspaceProvider } from './features/documents/document-workspace';
import { Router } from './router';
import './App.css';

export default function App() {
  return (
    <UploadProvider>
      <ChatProvider>
        <Router>
          {(props) => (
            <DocumentWorkspaceProvider>
              <WorkspaceShell>{props.children}</WorkspaceShell>
            </DocumentWorkspaceProvider>
          )}
        </Router>
      </ChatProvider>
    </UploadProvider>
  );
}
