// Greenway guide pages, linked from the area pages they start in or pass through.
export interface GreenwayLink { path: string; name: string; blurb: string; areaSlugs: string[] }

export const GREENWAYS: GreenwayLink[] = [
  {
    path: "/greenways/navankingscourt",
    name: "Navan to Kingscourt Greenway",
    blurb: "30 km of traffic-free old railway from Blackwater Park to Kingscourt, fully open since May 2024: route map, stops, elevation and history",
    areaSlugs: ["navan"],
  },
];

export const greenwaysForArea = (slug: string) => GREENWAYS.filter(g => g.areaSlugs.includes(slug));
