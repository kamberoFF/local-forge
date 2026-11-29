import type { TurnOutcome } from './history';

export const generationMessages = {
  saving: 'Saving the question…',
  requesting: 'Sending the question…',
  resolving: 'Resolving the follow-up…',
  retrieving: 'Retrieving PDF passages…',
  preparing: 'Preparing an answer…',
  writing: 'Writing the answer…',
};

export const outcomeMessages = {
  answered: 'Answer complete.',
  stopped: 'Answer stopped.',
  insufficient: 'The indexed documents don’t provide enough evidence to answer.',
  unavailable: 'Could not start an answer. Try again.',
  scope_unavailable: 'Your selected PDFs are unavailable.',
  interrupted: 'Answer incomplete. The request was interrupted.',
  failed: 'Answer incomplete. The service could not finish the reply.',
} satisfies Record<Exclude<TurnOutcome, 'pending'>, string>;
