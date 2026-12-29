export interface Section {
  name: string;
  description: string;
}

// The first section is the landing page. The rest are placeholders for now.
export const sections: Section[] = [
  {
    name: "Dashboard",
    description:
      "An autonomous multi-agent AI platform for YouTube and Instagram creators.",
  },
  { name: "AI Agents", description: "See what each agent is doing and review its work." },
  { name: "Research", description: "Explore trends and competitors in your niche." },
  { name: "Video Intelligence", description: "Analyze videos and find their highlights." },
  { name: "Content Planner", description: "Plan, write and approve upcoming content." },
  { name: "Analytics", description: "Track YouTube and Instagram performance." },
  { name: "Settings", description: "Manage your creator profile and connected accounts." },
];
