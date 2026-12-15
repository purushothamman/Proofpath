output "submissions_topic_id" {
  value = google_pubsub_topic.submissions.id
}

output "dlq_topic_id" {
  value = google_pubsub_topic.dlq.id
}
