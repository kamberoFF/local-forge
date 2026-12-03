import { paths } from '../../router';
import { isDocumentId } from './api';
import { documentHref } from './document-workspace';

export function previewReturnTarget(hash: string, documentId: string | undefined) {
  const context = new URLSearchParams(hash.slice(1));
  const chat = context.get('chat');
  const citation = context.get('citation');
  if (chat && isDocumentId(chat) && citation?.startsWith('citation-')) {
    return {
      href: `${paths.ask()}?${new URLSearchParams({ chat })}#${encodeURIComponent(citation)}`,
      label: 'Back to conversation',
      external: true,
    };
  }
  return {
    href: documentId ? documentHref(documentId) : paths(),
    label: 'Back to Documents',
    external: false,
  };
}
