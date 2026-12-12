/**
 * @generated SignedSource<<e457f549e3751c9b2d91449ee40b4d27>>
 * @lightSyntaxTransform
 */

/* tslint:disable */
/* eslint-disable */
// @ts-nocheck

import type { ConcreteRequest } from 'relay-runtime';
export type documentsRequestQuery$variables = {
  id: string;
};
export type documentsRequestQuery$data = {
  readonly request: {
    readonly decidedBy: string;
    readonly id: string;
    readonly owner: string;
    readonly revision: string;
    readonly state: string;
    readonly title: string;
  } | null | undefined;
};
export type documentsRequestQuery = {
  response: documentsRequestQuery$data;
  variables: documentsRequestQuery$variables;
};

const node: ConcreteRequest = (function(){
var v0 = [
  {
    "defaultValue": null,
    "kind": "LocalArgument",
    "name": "id"
  }
],
v1 = [
  {
    "alias": null,
    "args": [
      {
        "kind": "Variable",
        "name": "id",
        "variableName": "id"
      }
    ],
    "concreteType": "Request",
    "kind": "LinkedField",
    "name": "request",
    "plural": false,
    "selections": [
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "id",
        "storageKey": null
      },
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "owner",
        "storageKey": null
      },
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "title",
        "storageKey": null
      },
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "state",
        "storageKey": null
      },
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "revision",
        "storageKey": null
      },
      {
        "alias": null,
        "args": null,
        "kind": "ScalarField",
        "name": "decidedBy",
        "storageKey": null
      }
    ],
    "storageKey": null
  }
];
return {
  "fragment": {
    "argumentDefinitions": (v0/*:: as any*/),
    "kind": "Fragment",
    "metadata": null,
    "name": "documentsRequestQuery",
    "selections": (v1/*:: as any*/),
    "type": "Query",
    "abstractKey": null
  },
  "kind": "Request",
  "operation": {
    "argumentDefinitions": (v0/*:: as any*/),
    "kind": "Operation",
    "name": "documentsRequestQuery",
    "selections": (v1/*:: as any*/)
  },
  "params": {
    "cacheID": "f859a6cd9ebee71c2fde5b70d289fe7b",
    "id": null,
    "metadata": {},
    "name": "documentsRequestQuery",
    "operationKind": "query",
    "text": "query documentsRequestQuery(\n  $id: ID!\n) {\n  request(id: $id) {\n    id\n    owner\n    title\n    state\n    revision\n    decidedBy\n  }\n}\n"
  }
};
})();

(node as any).hash = "61168f7ff045d54f2bfc849cdbe31ea5";

export default node;
