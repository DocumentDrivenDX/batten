// Relay reads these templates at build time.
const graphql = String.raw;

export const requests = graphql`
  query documentsRequestsQuery($first: Int!, $after: String) {
    requests(first: $first, after: $after) {
      edges {
        node {
          id
          owner
          title
          state
          revision
          decidedBy
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
`;

export const request = graphql`
  query documentsRequestQuery($id: ID!) {
    request(id: $id) {
      id
      owner
      title
      state
      revision
      decidedBy
    }
  }
`;
