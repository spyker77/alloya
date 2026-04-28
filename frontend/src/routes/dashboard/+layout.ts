// Dashboard pages require client-side authentication (localStorage token)
// and use the api singleton with relative URLs, so SSR must be disabled.
export const ssr = false;
