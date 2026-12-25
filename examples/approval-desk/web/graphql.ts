import {API} from './api';
import {schemaDigest} from './schema-digest';

export class Refused extends Error {
  constructor(readonly code: string) {super(code);}
}

export async function read<Q extends {response: unknown; variables: unknown}>(query: {params: {text: string}}, variables: Q['variables'], actor: string): Promise<Q['response']> {
  const response = await fetch(API + 'graphql', {
    method: 'POST', headers: {'content-type': 'application/json', 'x-batten-actor': actor, 'x-lintel-api': schemaDigest},
    body: JSON.stringify({query: query.params.text, variables}),
  });
  if (response.status === 404 || response.status === 412) throw new Refused(String(response.status));
  const answer = await response.json();
  if (!answer.data) throw new Refused(answer.errors?.[0]?.extensions?.code || 'BUSY');
  return answer.data;
}
